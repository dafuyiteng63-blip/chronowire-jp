const JST_TIMEZONE = 'Asia/Tokyo';

/**
 * Formats a Date object as "YYYY年MM月DD日（曜） HH:mm JST" in Asia/Tokyo timezone,
 * ensuring consistent JST output even when built on UTC servers (GitHub Actions / Cloudflare Pages).
 */
export function formatDateTimeJST(date: Date): string {
  const formatter = new Intl.DateTimeFormat('ja-JP', {
    timeZone: JST_TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    weekday: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });

  const parts = formatter.formatToParts(date);
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return `${map.year}年${map.month}月${map.day}日(${map.weekday}) ${map.hour}:${map.minute} JST`;
}

/**
 * Formats a Date object as compact "YYYY.MM.DD HH:mm" in Asia/Tokyo timezone.
 */
export function formatCompactJST(date: Date): { datePart: string; timePart: string; isoJST: string } {
  const formatter = new Intl.DateTimeFormat('ja-JP', {
    timeZone: JST_TIMEZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });

  const parts = formatter.formatToParts(date);
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return {
    datePart: `${map.year}.${map.month}.${map.day}`,
    timePart: `${map.hour}:${map.minute}`,
    isoJST: `${map.year}-${map.month}-${map.day}T${map.hour}:${map.minute}:${map.second}+09:00`,
  };
}

/**
 * Determines the edition label (朝刊 / 昼刊 / 夕刊 / 号外) based on JST hour.
 */
export function getEditionLabel(date: Date): string {
  const hourStr = new Intl.DateTimeFormat('en-US', {
    timeZone: JST_TIMEZONE,
    hour: '2-digit',
    hour12: false,
  }).format(date);
  const hour = Number.parseInt(hourStr, 10) % 24;

  if (hour >= 5 && hour < 11) return '朝刊ダイジェスト';
  if (hour >= 11 && hour < 16) return '昼刊ダイジェスト';
  if (hour >= 16 && hour < 23) return '夕刊ダイジェスト';
  return '深夜ダイジェスト';
}
