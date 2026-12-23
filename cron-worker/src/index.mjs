/**
 * ChronoWire JP — 定刻配信用 Cloudflare Cron Worker
 *
 * GitHub Actions の `on: schedule` は共有キュー混雑により数十分〜数時間の遅延が発生するため、
 * 秒単位で正確な Cloudflare Workers Cron Triggers から GitHub REST API (`workflow_dispatch`) を呼び出します。
 *
 * スケジュール設計（日本時間 JST = UTC + 9時間）:
 *   - 56 21 * * * (UTC) = 06:56 JST 起動 -> Gemini生成 + Cloudflare Pagesビルド完了 = 07:00 JST ジャスト反映
 *   - 56 6 * * *  (UTC) = 15:56 JST 起動 -> Gemini生成 + Cloudflare Pagesビルド完了 = 16:00 JST ジャスト反映
 *
 * 必要な Worker Secret:
 *   - GITHUB_PAT : 対象リポジトリの Actions (Read and write) 権限を持つ Fine-grained Personal Access Token
 */

const CRON_TO_SLOT_JST = {
  "56 21 * * *": "07:00",
  "56 6 * * *": "16:00",
};

function inferSlotFromNowJst() {
  const jstNow = new Date(Date.now() + 9 * 60 * 60 * 1000);
  return jstNow.getUTCHours() < 12 ? "07:00" : "16:00";
}

async function dispatchGitHubWorkflow(cronExpression, env) {
  const token = (env.GITHUB_PAT || "").trim();
  if (!token) {
    throw new Error(
      "Worker Secret 'GITHUB_PAT' が未設定です。Cloudflare Worker の Settings -> Variables and Secrets から GITHUB_PAT を登録してください。"
    );
  }

  const owner = (env.GITHUB_OWNER || "dafuyiteng63-blip").trim();
  const repo = (env.GITHUB_REPO || "chronowire-jp").trim();
  const workflow = (env.GITHUB_WORKFLOW || "update-news.yml").trim();
  const ref = (env.GITHUB_REF || "main").trim();
  const scheduledSlot = CRON_TO_SLOT_JST[cronExpression] || inferSlotFromNowJst();

  const endpoint = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;

  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
      "User-Agent": "chronowire-jp-cron-worker",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({
      ref,
      inputs: {
        scheduled_slot: scheduledSlot,
      },
    }),
  });

  if (!response.ok) {
    const errorBody = await response.text();
    throw new Error(
      `GitHub workflow_dispatch API error (${response.status}): ${errorBody}`
    );
  }

  console.log(
    `[SUCCESS] Dispatched ${owner}/${repo} (${workflow}@${ref}) for JST ${scheduledSlot} edition (cron="${cronExpression}")`
  );
}

export default {
  async scheduled(controller, env, _ctx) {
    await dispatchGitHubWorkflow(controller.cron, env);
  },

  async fetch(_request, env) {
    return Response.json({
      ok: true,
      service: "chronowire-jp-cron",
      target_repository: `${env.GITHUB_OWNER || "dafuyiteng63-blip"}/${env.GITHUB_REPO || "chronowire-jp"}`,
      workflow: env.GITHUB_WORKFLOW || "update-news.yml",
      crons_utc: ["56 21 * * *", "56 6 * * *"],
      target_reflection_jst: ["07:00", "16:00"],
      github_pat_configured: Boolean((env.GITHUB_PAT || "").trim()),
    });
  },
};
