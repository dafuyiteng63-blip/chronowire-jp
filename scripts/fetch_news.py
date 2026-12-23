#!/usr/bin/env python3
"""
Gemini API (Google Search Grounding 有効) を用いて最新ニュースを自動収集し、
Astro Content Collections 用の Markdown 記事 (src/content/news/YYYY-MM-DD-HHMM.md) を生成するスクリプト。

必要な環境変数:
  GEMINI_API_KEY        : Google AI Studio で発行した Gemini API キー
オプション環境変数:
  GEMINI_MODEL          : 使用するモデル名（未設定時は DEFAULT_MODEL を使用）
  GEMINI_THINKING_LEVEL : 思考レベル（MINIMAL / LOW / MEDIUM / HIGH / XHIGH、未設定時は DEFAULT_THINKING_LEVEL）
  PROMPT_FILE           : システムプロンプトファイルのパス（未設定時は scripts/prompt.txt）
  SCHEDULED_SLOT        : 定時配信枠（"07:00" または "16:00"。事前生成時に公開時刻をジャストに揃える＆重複起動を防止）
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.parse import urlparse

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
import yaml

# ==============================================================================
# 設定定数（モデル名や思考レベルはここの定数、または環境変数で簡単に変更できます）
# ==============================================================================
DEFAULT_MODEL = "gemini-helium"
# 他の選択肢例: "gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.5-flash-lite", "gemini-4-neon" など

DEFAULT_THINKING_LEVEL = "MEDIUM"
# 選択肢: "MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"（空文字 "" にするとモデル既定値を使用）

# 重複排除のために参照する直近記事の最大件数と最大文字数（入力トークン肥大化・コスト増を防止）
RECENT_ARTICLES_LIMIT = 6       # 直近6回分（1日2回配信で約3日分）を参照
MAX_RECENT_DIGEST_CHARS = 2600  # 最大約2,600文字（約1,300〜1,600トークン＝1回あたり約0.2〜0.3円以下）に制限

# GitHub Actions の schedule (UTC cron) と日本時間 (JST) 定時配信枠の対応表
CRON_TO_SLOT_JST: dict[str, str] = {
    "56 21 * * *": "07:00",
    "0 22 * * *": "07:00",
    "56 6 * * *": "16:00",
    "0 7 * * *": "16:00",
}

JST = timezone(timedelta(hours=9), name="JST")
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DEFAULT_PROMPT_PATH = SCRIPT_DIR / "prompt.txt"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "src" / "content" / "news"


@dataclass(frozen=True)
class GroundingSource:
    """Google検索グラウンディングから抽出された出典URL情報。"""

    number: int
    title: str
    uri: str
    domain: str = ""

    @property
    def display_label(self) -> str:
        clean_title = re.sub(r"\s+", " ", self.title).strip()
        clean_domain = self.domain.strip()
        if not clean_domain:
            parsed = urlparse(self.uri)
            if parsed.netloc and "vertexaisearch.cloud.google.com" not in parsed.netloc:
                clean_domain = parsed.netloc

        if clean_title and clean_domain and clean_domain.lower() not in clean_title.lower():
            return f"{clean_title} ({clean_domain})"
        if clean_title:
            return clean_title
        if clean_domain:
            return clean_domain
        return self.uri


def get_edition_name(dt_jst: datetime) -> str:
    """JSTの時刻に応じた配信枠名を返す。"""
    hour = dt_jst.hour
    if 5 <= hour < 12:
        return "朝刊（07:00便）"
    if 12 <= hour < 15:
        return "昼刊（午後便）"
    if 15 <= hour < 23:
        return "夕刊（16:00便）"
    return "深夜便"


def resolve_scheduled_slot(
    raw_slot: str,
    github_event_name: str = "",
    github_event_schedule: str = "",
) -> str:
    """
    明示指定された定時枠（例: "07:00", "16:00"）または GitHub Actions の schedule イベントから
    対象となる JST 定時配信枠（"HH:MM"）を解決する。手動の即時テスト実行時は空文字 "" を返す。
    """
    cleaned = raw_slot.strip()
    if cleaned:
        match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", cleaned)
        if not match:
            raise ValueError(
                f"無効な --scheduled-slot 形式です: '{raw_slot}'（'07:00' や '16:00' の形式で指定してください）"
            )
        return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"

    if github_event_name.strip() == "schedule":
        return CRON_TO_SLOT_JST.get(github_event_schedule.strip(), "")

    return ""


def compute_slot_datetime_jst(now_jst: datetime, slot_hhmm: str) -> datetime:
    """
    現在時刻 (JST) と定時枠 ("HH:MM") から、今回の実行が対象とする基準日時 (JST) を算出する。
    - 事前トリガー（例: 06:56 起動 -> 同日 07:00）に対応
    - GitHub Actions schedule の大幅遅延で日付を跨いだ場合（例: 16:00枠が翌02:00に起動 -> 前日 16:00）にも対応
    """
    hour_str, minute_str = slot_hhmm.split(":")
    candidate = now_jst.replace(
        hour=int(hour_str),
        minute=int(minute_str),
        second=0,
        microsecond=0,
    )
    if (candidate - now_jst) > timedelta(hours=2):
        return candidate - timedelta(days=1)
    if (now_jst - candidate) > timedelta(hours=20):
        return candidate + timedelta(days=1)
    return candidate


def find_existing_slot_article(
    news_dir: Path,
    slot_dt_jst: datetime,
    check_newer_articles: bool = False,
) -> Path | None:
    """
    対象の定時配信枠の記事が既に生成済みかを確認し、存在する場合はそのパスを返す。
    GitHub Actions の遅延 schedule フォールバック実行時（check_newer_articles=True）は、
    対象枠の15分前以降に別の記事が配信済みの場合も重複防止のためスキップ対象とする。
    """
    exact_path = news_dir / f"{slot_dt_jst.strftime('%Y-%m-%d-%H%M')}.md"
    if exact_path.is_file():
        return exact_path

    if check_newer_articles and news_dir.is_dir():
        cutoff_stem = (slot_dt_jst - timedelta(minutes=15)).strftime("%Y-%m-%d-%H%M")
        for md_path in sorted(news_dir.glob("*.md"), key=lambda p: p.name, reverse=True):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{4}", md_path.stem):
                if md_path.stem >= cutoff_stem:
                    return md_path

    return None


def load_system_prompt(prompt_path: Path) -> str:
    """別ファイル（scripts/prompt.txt）からシステムプロンプトを読み込む。"""
    if not prompt_path.is_file():
        raise FileNotFoundError(
            f"プロンプトファイルが見つかりません: {prompt_path}\n"
            "scripts/prompt.txt が存在するか確認してください。"
        )
    content = prompt_path.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError(f"プロンプトファイルが空です: {prompt_path}")
    return content


def strip_markdown_links(text: str) -> str:
    """Markdownリンク `[label](url)` や引用バッジ `[[1]](url)` からURLを除去してテキストのみ残す。"""
    # `[[1]](url)` のような引用番号リンクは丸ごと除去
    no_cite = re.sub(r"\s*\[\[\d+\]\]\([^)]+\)", "", text)
    # 通常の `[label](url)` は `label` のみ残す
    no_links = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", no_cite)
    # 裸のURLも除去
    no_raw_urls = re.sub(r"https?://\S+", "", no_links)
    return re.sub(r"\s+", " ", no_raw_urls).strip()


def build_recent_topics_digest(
    news_dir: Path,
    max_articles: int = RECENT_ARTICLES_LIMIT,
    max_chars: int = MAX_RECENT_DIGEST_CHARS,
) -> str:
    """
    直近の配信済み記事（src/content/news/*.md）から、タイトル・各トピック見出し・1行要点のみを
    超軽量なダイジェストとして抽出する（本文や長いURLは一切含めず入力トークンコストを最小化）。
    """
    if not news_dir.is_dir():
        return ""

    md_files = sorted(news_dir.glob("*.md"), key=lambda p: p.name, reverse=True)[:max_articles]
    if not md_files:
        return ""

    entries_text: list[str] = []
    total_chars = 0

    for idx, md_path in enumerate(md_files):
        try:
            raw_content = md_path.read_text(encoding="utf-8")
        except OSError:
            continue

        meta, body = parse_frontmatter_and_body(raw_content)
        article_title = strip_markdown_links(str(meta.get("title") or md_path.stem))
        date_val = str(meta.get("date") or md_path.stem)[:16].replace("T", " ")

        # 本文から番号付きトピック見出し（### 1. ... / #### 1. ...）と直後の【要点】を抽出
        topics: list[str] = []
        lines = body.splitlines()
        for i, line in enumerate(lines):
            heading_match = re.match(r"^#{3,4}\s*(\d+\.\s*.+)$", line.strip())
            if not heading_match:
                continue

            heading_text = strip_markdown_links(heading_match.group(1))
            point_text = ""

            # 直近2記事（直近1日分）は続報判定の精度向上のため1行【要点】（最大58文字）も添え、3〜6記事目は見出しのみで軽量化する
            if idx < 2:
                for lookahead in lines[i + 1 : i + 6]:
                    la_stripped = lookahead.strip()
                    if la_stripped.startswith("#"):
                        break
                    if "【要点】" in la_stripped:
                        cleaned_point = strip_markdown_links(la_stripped)
                        cleaned_point = re.sub(r"^\*+\s*【要点】\s*\*+\s*:?\s*", "", cleaned_point)
                        cleaned_point = cleaned_point.replace("【要点】", "").strip()
                        if len(cleaned_point) > 58:
                            cleaned_point = cleaned_point[:58] + "…"
                        point_text = cleaned_point
                        break

            if point_text:
                topics.append(f"  - {heading_text}（既報内容: {point_text}）")
            else:
                topics.append(f"  - {heading_text}")

        # もし番号付き見出しが見つからない旧形式記事の場合は summary だけ使う
        if not topics:
            summary_fallback = strip_markdown_links(str(meta.get("summary") or ""))[:110]
            if summary_fallback:
                topics.append(f"  - 要約: {summary_fallback}")

        block = f"■ {date_val} 配信：{article_title}\n" + "\n".join(topics)
        if total_chars + len(block) > max_chars:
            remaining = max_chars - total_chars
            if remaining > 120:
                entries_text.append(block[:remaining].rsplit("\n", 1)[0])
            break

        entries_text.append(block)
        total_chars += len(block) + 1

    return "\n".join(entries_text).strip()


def strip_outer_markdown_fence(text: str) -> str:
    """モデルが回答全体を ```markdown ... ``` 等で囲んだ場合に外側のフェンスを除去する。"""
    stripped = text.strip()
    fence_match = re.match(
        r"^```(?:markdown|md|yaml)?\s*\n(.*?)\n```\s*$",
        stripped,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fence_match:
        return fence_match.group(1).strip()
    return stripped


def parse_frontmatter_and_body(raw_text: str) -> tuple[dict[str, Any], str]:
    """
    モデル出力から YAML Frontmatter と Markdown 本文を分離・パースする。
    コロンを含む未クォート文字列などで YAML パースが失敗した場合のフォールバックも備える。
    """
    cleaned = strip_outer_markdown_fence(raw_text)

    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", cleaned, flags=re.DOTALL)
    if not fm_match:
        return {}, cleaned

    fm_raw, body = fm_match.group(1), fm_match.group(2).strip()

    try:
        parsed = yaml.safe_load(fm_raw)
        if isinstance(parsed, dict):
            return parsed, body
    except yaml.YAMLError:
        pass

    # フォールバック: 行ベースで主要キー (title, summary, tags) を救出
    fallback: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in fm_raw.splitlines():
        list_item = re.match(r"^\s*-\s+(.+)$", line)
        if list_item and current_list_key:
            val = list_item.group(1).strip().strip("\"'")
            if val:
                fallback.setdefault(current_list_key, []).append(val)
            continue

        kv_match = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if kv_match:
            key, raw_val = kv_match.group(1).strip(), kv_match.group(2).strip()
            if raw_val == "":
                current_list_key = key
                fallback[key] = []
            else:
                current_list_key = None
                if raw_val.startswith("[") and raw_val.endswith("]"):
                    items = [
                        item.strip().strip("\"'")
                        for item in raw_val[1:-1].split(",")
                        if item.strip().strip("\"'")
                    ]
                    fallback[key] = items
                else:
                    fallback[key] = raw_val.strip("\"'")

    return fallback, body


def normalize_metadata(
    raw_meta: dict[str, Any],
    body: str,
    now_jst: datetime,
) -> tuple[dict[str, Any], str]:
    """
    Astro Content Collections のスキーマ (title, date, tags, summary) に適合するよう正規化する。
    """
    # 1. title
    title = str(raw_meta.get("title") or "").strip()
    if not title:
        h1_match = re.match(r"^#\s+(.+?)\s*\n+(.*)$", body, flags=re.DOTALL)
        if h1_match:
            title = h1_match.group(1).strip()
            body = h1_match.group(2).strip()
        else:
            title = f"{now_jst.strftime('%Y年%m月%d日')} {get_edition_name(now_jst)} ニュースダイジェスト"

    # 2. date (ISO 8601 形式・時刻および JST +09:00 オフセット付き)
    iso_date = now_jst.isoformat(timespec="seconds")

    # 3. tags
    raw_tags = raw_meta.get("tags")
    tags: list[str] = []
    if isinstance(raw_tags, list):
        for item in raw_tags:
            tag_str = str(item).strip().lstrip("#")
            if tag_str and tag_str not in tags:
                tags.append(tag_str)
    elif isinstance(raw_tags, str) and raw_tags.strip():
        for part in re.split(r"[,、/]", raw_tags):
            tag_str = part.strip().lstrip("#")
            if tag_str and tag_str not in tags:
                tags.append(tag_str)

    if not tags:
        tags = ["ニュースダイジェスト", "最新動向"]

    # 4. summary
    summary = re.sub(r"\s+", " ", str(raw_meta.get("summary") or "")).strip()
    if not summary:
        for line in body.splitlines():
            stripped = line.strip()
            if (
                stripped
                and not stripped.startswith(("#", "-", "*", "|", ">", "```"))
                and len(stripped) >= 20
            ):
                summary = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", stripped)
                summary = summary[:160] + ("…" if len(summary) > 160 else "")
                break
        if not summary:
            summary = f"{now_jst.strftime('%Y年%m月%d日 %H:%M')}（JST）時点の主要ニュースをGoogle検索グラウンディングで収集・要約したダイジェスト記事です。"

    normalized = {
        "title": title,
        "date": iso_date,
        "tags": tags,
        "summary": summary,
    }
    return normalized, body


def extract_grounding_data(
    response: Any,
) -> tuple[list[GroundingSource], dict[int, int], list[Any], list[str]]:
    """
    Gemini API レスポンスから grounding_metadata（出典チャンク、サポート箇所、検索クエリ）を抽出する。
    """
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return [], {}, [], []

    metadata = getattr(candidates[0], "grounding_metadata", None)
    if not metadata:
        return [], {}, [], []

    chunks = getattr(metadata, "grounding_chunks", None) or []
    supports = getattr(metadata, "grounding_supports", None) or []
    raw_queries = getattr(metadata, "web_search_queries", None) or []
    search_queries = [str(q).strip() for q in raw_queries if q and str(q).strip()]

    sources: list[GroundingSource] = []
    uri_to_source_num: dict[str, int] = {}
    chunk_to_source_num: dict[int, int] = {}

    for idx, chunk in enumerate(chunks):
        web = getattr(chunk, "web", None)
        if not web:
            continue
        uri = str(getattr(web, "uri", "") or "").strip()
        if not uri or not uri.startswith(("http://", "https://")):
            continue

        title = str(getattr(web, "title", "") or "").strip()
        domain = str(getattr(web, "domain", "") or "").strip()

        if uri not in uri_to_source_num:
            source_num = len(sources) + 1
            uri_to_source_num[uri] = source_num
            sources.append(
                GroundingSource(
                    number=source_num,
                    title=title,
                    uri=uri,
                    domain=domain,
                )
            )
        chunk_to_source_num[idx] = uri_to_source_num[uri]

    return sources, chunk_to_source_num, list(supports), search_queries


def shorten_bare_urls_in_tables(body: str, uri_to_label: dict[str, str]) -> str:
    """
    Markdownテーブル行（| ... |）の中に生の長いURL（https://...）が直接書かれている場合、
    表の横幅崩れを防ぐため `[媒体名](https://...)` または `[出典](https://...)` に自動短縮する。
    """
    formatted_lines: list[str] = []
    bare_url_pattern = re.compile(r"(?<!\]\()(?<!\()(https?://[^\s|)\]>]+)")

    for line in body.splitlines():
        if line.lstrip().startswith("|"):
            def replace_table_url(match: re.Match[str]) -> str:
                url = match.group(1)
                label = uri_to_label.get(url)
                if not label or label == url:
                    parsed = urlparse(url)
                    if parsed.netloc and "vertexaisearch.cloud.google.com" not in parsed.netloc:
                        label = parsed.netloc
                    else:
                        label = "出典リンク"
                safe_label = label.replace("[", "［").replace("]", "］").replace("|", "｜")
                return f"[{safe_label}]({url})"

            line = bare_url_pattern.sub(replace_table_url, line)
        formatted_lines.append(line)

    return "\n".join(formatted_lines)


def enrich_body_with_grounding_links(
    body: str,
    sources: list[GroundingSource],
    chunk_to_source_num: dict[int, int],
    supports: list[Any],
) -> str:
    """
    グラウンディングメタデータの出典URLを用いて:
      1. テーブル内の生URLの短縮リンク化
      2. 本文中の未リンク引用番号（例: [1]）や grounding_supports 対応文末へのインライン出典リンク補完
      3. 記事末尾への「参考リンク・出典」一覧セクションの自動整形・付与
    を行う。
    """
    uri_to_label = {src.uri: src.display_label for src in sources}
    enriched = shorten_bare_urls_in_tables(body.strip(), uri_to_label)

    if not sources:
        return enriched

    source_by_num = {src.number: src for src in sources}

    # 1-A. モデルが `[1]` のような裸の引用番号を出力している場合、`[[1]](uri)` にリンク補完
    def replace_bare_citation(match: re.Match[str]) -> str:
        num = int(match.group(1))
        src = source_by_num.get(num)
        if not src:
            return match.group(0)
        return f"[[{num}]]({src.uri})"

    enriched = re.sub(r"(?<!\[)\[(\d+)\](?!\()", replace_bare_citation, enriched)

    # 1-B. grounding_supports のセグメントテキストに基づく安全なインライン出典リンク補完
    # 読みやすさのため1箇所あたり最大2件までに抑え、見出し・テーブル・情報源行はスキップする
    lines = enriched.splitlines()

    for support in supports:
        segment = getattr(support, "segment", None)
        chunk_indices = getattr(support, "grounding_chunk_indices", None) or []
        seg_text = str(getattr(segment, "text", "") or "").strip() if segment else ""

        if len(seg_text) < 15 or "\n" in seg_text:
            continue

        cite_nums: list[int] = []
        for c_idx in chunk_indices:
            s_num = chunk_to_source_num.get(c_idx)
            if s_num and s_num not in cite_nums:
                cite_nums.append(s_num)
        if not cite_nums:
            continue

        citation_badge = " " + "".join(
            f"[[{num}]]({source_by_num[num].uri})" for num in cite_nums[:2]
        )

        in_code_block = False
        for i, line in enumerate(lines):
            stripped_line = line.strip()
            if stripped_line.startswith("```"):
                in_code_block = not in_code_block
                continue
            if in_code_block:
                continue
            if stripped_line.startswith(("#", "|", ">")) or "**情報源**" in stripped_line or "**主な情報源**" in stripped_line:
                continue
            if seg_text in line:
                if any(source_by_num[num].uri in line for num in cite_nums[:2]):
                    break
                lines[i] = line.replace(seg_text, f"{seg_text}{citation_badge}", 1)
                break

    enriched = "\n".join(lines).strip()

    # 2. 記事末尾に「参考リンク・出典」セクションを自動整形して追加
    reference_lines = [
        "",
        "---",
        "",
        "## 参考リンク・出典",
        "",
    ]
    for src in sources:
        safe_label = src.display_label.replace("[", "［").replace("]", "］")
        reference_lines.append(f"{src.number}. [{safe_label}]({src.uri})")

    enriched = enriched + "\n" + "\n".join(reference_lines)
    return enriched.strip()


def build_markdown_document(frontmatter: dict[str, Any], body: str) -> str:
    """YAML Frontmatter と Markdown 本文を結合して最終的な .md 文字列を生成する。"""
    yaml_str = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=1000,
    ).strip()
    return f"---\n{yaml_str}\n---\n\n{body.strip()}\n"


def build_user_prompt(now_jst: datetime, recent_topics_digest: str) -> str:
    """現在時刻と直近の配信済みトピック一覧（軽量ダイジェスト）を組み合わせたユーザープロンプトを生成する。"""
    edition = get_edition_name(now_jst)
    parts = [
        f"現在日時（日本時間 JST）: {now_jst.strftime('%Y年%m月%d日 %H:%M')}（{edition}）",
        "Google検索を使用して最新の主要ニュースを調査し、指示されたフォーマットと読みやすさのルールに従って本日のニュースレポート記事を作成してください。",
    ]

    if recent_topics_digest:
        parts.append(
            "\n# 直近の配信済みトピック一覧（重複排除・続報判定用）\n"
            "以下は直近の配信で既に取り上げたトピックです。\n"
            "- **単純な重複・再掲の禁止**：下記と実質的に同じ発表・同じ出来事の焼き直しは取り上げないでください。"
            "代わりに、まだ取り上げていない新しい発表・別企業/別地域のプロジェクト・最新の審議会/市場データ・技術動向を検索して発掘してください。\n"
            "- **有益な「続報」は掲載OK**：既報トピックであっても、前回配信以降に**新たな事実・進展（追加の公式発表、具体的な金額・条件・設計詳細の新たな判明、他社・政府・市場の新たな反応、後続資料の公開など）**が確認できた場合は、見出し先頭に **`【続報】`** を付けて取り上げてください。"
            "その際、既報の基本概要のおさらいは1文にとどめ、**「前回から何が新しく判明・進展したのか（差分と新たな示唆）」**を中心に解説してください。\n\n"
            f"{recent_topics_digest}"
        )

    return "\n".join(parts)


def generate_grounded_news(
    api_key: str,
    model_name: str,
    thinking_level: str,
    system_prompt: str,
    user_prompt: str,
    max_retries: int = 3,
) -> Any:
    """Google Search Grounding を有効にして Gemini API を呼び出す。"""
    client = genai.Client(api_key=api_key)
    grounding_tool = types.Tool(google_search=types.GoogleSearch())

    thinking_cfg = None
    normalized_level = thinking_level.strip().upper()
    if normalized_level and normalized_level != "NONE":
        thinking_cfg = types.ThinkingConfig(thinking_level=normalized_level)

    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=[grounding_tool],
        thinking_config=thinking_cfg,
        temperature=0.3,
    )

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            level_label = normalized_level if thinking_cfg else "DEFAULT"
            print(
                f"[INFO] Gemini API 呼び出し中 (model={model_name}, thinking_level={level_label}, attempt={attempt}/{max_retries})..."
            )
            response = client.models.generate_content(
                model=model_name,
                contents=user_prompt,
                config=config,
            )
            if not getattr(response, "text", None):
                raise RuntimeError("Gemini API から空のテキストレスポンスが返されました。")
            return response
        except genai_errors.ClientError as exc:
            status_code = getattr(exc, "code", None)
            if status_code != 429:
                raise RuntimeError(f"Gemini API クライアントエラー ({status_code}): {exc}") from exc
            last_error = exc
        except Exception as exc:  # noqa: BLE001
            last_error = exc

        if attempt < max_retries:
            wait_sec = 2**attempt
            print(
                f"[WARN] API 呼び出しに失敗しました ({last_error})。{wait_sec}秒後にリトライします...",
                file=sys.stderr,
            )
            time.sleep(wait_sec)

    raise RuntimeError(f"Gemini API の呼び出しに {max_retries} 回失敗しました: {last_error}") from last_error


def build_dry_run_mock_response(now_jst: datetime) -> Any:
    """APIキー未設定時のローカル動作検証用（--dry-run）モックレスポンスを生成する。"""

    @dataclass
    class MockCandidate:
        grounding_metadata: types.GroundingMetadata

    @dataclass
    class MockResponse:
        text: str
        candidates: list[MockCandidate]

    seg_line = "国内の主要クラウド事業者は次世代AIデータセンターへの投資計画を相次いで発表しました。"
    sample_text = f"""---
title: "【Dry Run検証】次世代AIインフラ投資と国内エネルギー動向 ({now_jst.strftime('%m/%d %H:%M')})"
tags:
  - "CCS"
  - "電力業界"
  - "カーボンニュートラル"
summary: "ローカルテスト（--dry-run）で生成された検証用ニュース記事です。YAML Frontmatterおよびグラウンディング出典リンクの自動整形動作を確認できます。"
---

## 本日のハイライト

- **AIデータセンター投資**：{seg_line}
- **オープン標準の策定**：産業横断でのガバナンス指針の改定案が公開されました [2]。

| 分野 | トピック | 注目ポイント | 出典 |
| :--- | :--- | :--- | :--- |
| AIインフラ | 国内データセンター増強 | 省電力液冷サーバーの導入拡大 | https://ai.google.dev/gemini-api/docs/google-search |
| ガバナンス | 運用ガイドライン改定 | 検索グラウンディング等の出典明示を推奨 | [Astro Docs](https://docs.astro.build/ja/guides/content-collections/) |

## 【最重点】CCS（二酸化炭素回収・貯留）動向

### 1. 次世代AIデータセンター投資が加速

**【要点】** 製造業および金融機関向けの推論需要拡大を受け、国内拠点での脱炭素電源・計算資源の増強が進んでいます。

製造業および金融機関向けの推論需要の拡大を受け、国内拠点での計算資源増強が進んでいます。

> 「信頼性の高い情報基盤と出典の透明性が、企業における生成AI活用の鍵となる」
"""

    grounding_meta = types.GroundingMetadata(
        web_search_queries=["日本 AIデータセンター 投資 最新ニュース", "AIガバナンス ガイドライン 改定"],
        grounding_chunks=[
            types.GroundingChunk(
                web=types.GroundingChunkWeb(
                    uri="https://ai.google.dev/gemini-api/docs/google-search",
                    title="Grounding with Google Search",
                    domain="ai.google.dev",
                )
            ),
            types.GroundingChunk(
                web=types.GroundingChunkWeb(
                    uri="https://docs.astro.build/ja/guides/content-collections/",
                    title="コンテンツコレクション - Astro Docs",
                    domain="docs.astro.build",
                )
            ),
        ],
        grounding_supports=[
            types.GroundingSupport(
                segment=types.Segment(
                    start_index=0,
                    end_index=len(seg_line.encode("utf-8")),
                    text=seg_line,
                ),
                grounding_chunk_indices=[0],
            )
        ],
    )
    return MockResponse(
        text=sample_text,
        candidates=[MockCandidate(grounding_metadata=grounding_meta)],
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gemini API + Google Search Grounding で最新ニュース記事を生成します。"
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("GEMINI_MODEL", DEFAULT_MODEL),
        help=f"使用する Gemini モデル名 (デフォルト: 環境変数 GEMINI_MODEL または {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--thinking-level",
        default=os.environ.get("GEMINI_THINKING_LEVEL", DEFAULT_THINKING_LEVEL),
        help=f"思考レベル MINIMAL/LOW/MEDIUM/HIGH/XHIGH (デフォルト: {DEFAULT_THINKING_LEVEL})",
    )
    parser.add_argument(
        "--prompt",
        type=Path,
        default=Path(os.environ.get("PROMPT_FILE", str(DEFAULT_PROMPT_PATH))),
        help="システムプロンプトファイルのパス (デフォルト: scripts/prompt.txt)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="生成した Markdown の保存先ディレクトリ (デフォルト: src/content/news)",
    )
    parser.add_argument(
        "--scheduled-slot",
        default=os.environ.get("SCHEDULED_SLOT", ""),
        help="定時配信枠（例: 07:00 または 16:00）。事前起動時に公開時刻をジャストに揃え、同枠の重複生成を防止します。",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="定時配信枠の記事が既に存在する場合でもスキップせず生成を実行します。",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Gemini API を呼び出さずモックデータで変換・整形ロジックをテストし標準出力へ表示します（ファイル保存なし）。",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    now_jst = datetime.now(JST)

    github_event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip()
    github_event_schedule = os.environ.get("GITHUB_EVENT_SCHEDULE", "").strip()
    scheduled_slot = resolve_scheduled_slot(
        args.scheduled_slot,
        github_event_name=github_event_name,
        github_event_schedule=github_event_schedule,
    )

    system_prompt = load_system_prompt(args.prompt)
    print(f"[INFO] プロンプト読み込み完了: {args.prompt}")
    print(f"[INFO] 実行時刻 (JST): {now_jst.isoformat(timespec='seconds')}")

    publish_dt_jst = now_jst
    if scheduled_slot:
        slot_dt_jst = compute_slot_datetime_jst(now_jst, scheduled_slot)
        is_fallback_schedule = github_event_name == "schedule"
        existing_article = find_existing_slot_article(
            args.output_dir,
            slot_dt_jst,
            check_newer_articles=is_fallback_schedule,
        )
        if existing_article and not args.force and not args.dry_run:
            print(
                f"[INFO] 定時配信枠 ({slot_dt_jst.strftime('%Y-%m-%d %H:%M')} JST) は既に配信済みのためスキップします: {existing_article.name}"
            )
            return 0

        delta_sec = (now_jst - slot_dt_jst).total_seconds()
        if -30 * 60 <= delta_sec <= 20 * 60 or args.dry_run:
            publish_dt_jst = slot_dt_jst
            print(
                f"[INFO] 定時配信枠 ({scheduled_slot}) に合わせて記事公開時刻を {publish_dt_jst.isoformat(timespec='seconds')} に設定します。"
            )
        else:
            print(
                f"[INFO] 定時配信枠 ({scheduled_slot}) から離れた時刻に起動したため、実時刻 {publish_dt_jst.isoformat(timespec='seconds')} を記録します。"
            )

    recent_digest = build_recent_topics_digest(args.output_dir)
    if recent_digest:
        print(
            f"[INFO] 直近記事から重複排除用ダイジェストを抽出しました ({len(recent_digest)} 文字)"
        )
    user_prompt = build_user_prompt(publish_dt_jst, recent_digest)

    if args.dry_run:
        print("[INFO] --dry-run モードで実行します（API呼び出しおよびファイル書き込みは行いません）。")
        if recent_digest:
            print("\n[DRY-RUN] モデルへ渡す既報トピック一覧ダイジェスト:")
            print("-" * 72)
            print(recent_digest)
            print("-" * 72)
        response = build_dry_run_mock_response(publish_dt_jst)
    else:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            print(
                "[ERROR] 環境変数 GEMINI_API_KEY が設定されていません。\n"
                "  ローカル実行例: export GEMINI_API_KEY='あなたのAPIキー'\n"
                "  APIキーなしで整形動作のみ確認する場合: python scripts/fetch_news.py --dry-run",
                file=sys.stderr,
            )
            return 1

        response = generate_grounded_news(
            api_key=api_key,
            model_name=args.model,
            thinking_level=args.thinking_level,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )

    raw_meta, raw_body = parse_frontmatter_and_body(response.text)
    frontmatter, normalized_body = normalize_metadata(raw_meta, raw_body, publish_dt_jst)

    sources, chunk_to_source_num, supports, search_queries = extract_grounding_data(response)
    if search_queries:
        print(f"[INFO] 実行されたGoogle検索クエリ: {', '.join(search_queries)}")
    print(f"[INFO] 抽出されたグラウンディング出典数: {len(sources)} 件")

    final_body = enrich_body_with_grounding_links(
        body=normalized_body,
        sources=sources,
        chunk_to_source_num=chunk_to_source_num,
        supports=supports,
    )
    markdown_doc = build_markdown_document(frontmatter, final_body)

    filename = f"{publish_dt_jst.strftime('%Y-%m-%d-%H%M')}.md"
    output_path = args.output_dir / filename

    if args.dry_run:
        print(f"\n[DRY-RUN] 保存予定ファイル名: {output_path}")
        print("=" * 72)
        print(markdown_doc)
        print("=" * 72)
        return 0

    args.output_dir.mkdir(parents=True, exist_ok=True)
    output_path.write_text(markdown_doc, encoding="utf-8")
    print(f"[SUCCESS] ニュース記事を保存しました: {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
