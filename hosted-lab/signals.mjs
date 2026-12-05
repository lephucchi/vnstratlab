import { html, vnd } from './ui.mjs';

const signalTickers = ['CII', 'REE'];
const signalKey = 'market-signals.json';
const historyUrl = 'https://dchart-api.vndirect.com.vn/dchart/history';
const vnOffset = 7 * 3_600_000;
const volumeMultiple = 1.5;
const signalLabels = { hold: 'Giữ / theo dõi', add: 'Cân nhắc mua thêm', trim: 'Cân nhắc bán bớt' };
const signalReasons = {
  range: 'Giá đóng cửa còn trong vùng 20 phiên trước.',
  unconfirmed_up: 'Giá vượt đỉnh nhưng khối lượng chưa xác nhận.',
  unconfirmed_down: 'Giá xuyên đáy nhưng khối lượng chưa xác nhận.',
  confirmed_up: 'Giá vượt đỉnh và khối lượng cao hơn 1,5 lần bình quân.',
  confirmed_down: 'Giá xuyên đáy và khối lượng cao hơn 1,5 lần bình quân.',
};

function vietnamDay(timestamp) {
  return new Date(timestamp + vnOffset).toISOString().slice(0, 10);
}

export function assessDchart(ticker, payload, session) {
  const { t, c, v, s } = payload;
  if (!signalTickers.includes(ticker) || s !== 'ok' || ![t, c, v].every(Array.isArray) ||
      t.length < 21 || t.length > 60 || c.length !== t.length || v.length !== t.length) {
    throw new Error(`Missing 21 daily bars for ${ticker}`);
  }
  const bars = t.map((stamp, i) => {
    if (!Number.isSafeInteger(stamp) || stamp < 0 || stamp > 4_000_000_000 ||
        !Number.isFinite(c[i]) || c[i] <= 0 || c[i] > 10_000 || !Number.isSafeInteger(v[i]) || v[i] <= 0) {
      throw new Error(`Invalid daily bar for ${ticker}`);
    }
    return { date: vietnamDay(stamp * 1000), close: Math.round(c[i] * 1000), volume: v[i] };
  }).sort((left, right) => left.date.localeCompare(right.date));
  if (new Set(bars.map((bar) => bar.date)).size !== bars.length || bars.at(-1).date !== session) {
    throw new Error(`Duplicate or incomplete session for ${ticker}`);
  }
  const lookback = bars.slice(-21);
  if (lookback.some((bar, i) => i > 0 && Math.abs(bar.close / lookback[i - 1].close - 1) > 0.075)) {
    throw new Error(`Unverified price discontinuity for ${ticker}`);
  }
  const prior = lookback.slice(0, -1);
  const last = lookback.at(-1);
  const upper = Math.max(...prior.map((bar) => bar.close));
  const lower = Math.min(...prior.map((bar) => bar.close));
  const ratio = last.volume / (prior.reduce((sum, bar) => sum + bar.volume, 0) / prior.length);
  const direction = last.close > upper ? 'up' : (last.close < lower ? 'down' : '');
  const confirmed = ratio > volumeMultiple;
  return {
    ticker, close: last.close, upper, lower, volumeRatio: Number(ratio.toFixed(2)),
    signal: !direction || !confirmed ? 'hold' : direction === 'up' ? 'add' : 'trim',
    reason: direction ? `${confirmed ? 'confirmed' : 'unconfirmed'}_${direction}` : 'range',
  };
}

async function loadDchart(ticker, session) {
  const end = Date.parse(`${session}T00:00:00Z`);
  const url = new URL(historyUrl);
  url.search = new URLSearchParams({
    resolution: 'D', symbol: ticker, from: String(end / 1000 - 60 * 86_400), to: String(end / 1000 + 86_400),
  });
  const response = await fetch(url, { redirect: 'error', signal: AbortSignal.timeout(10_000) });
  if (!response.ok) throw new Error(`VNDIRECT history returned HTTP ${response.status}`);
  return assessDchart(ticker, await response.json(), session);
}

export async function scheduledSignals(event, env) {
  if (env.DCHART_DAILY_ENABLED !== 'true') return;
  const session = vietnamDay(event.scheduledTime);
  const day = new Date(`${session}T00:00:00Z`).getUTCDay();
  if (day === 0 || day === 6) return;
  const existing = await env.PORTFOLIO.get(signalKey);
  const prior = existing ? await existing.json() : null;
  if (prior?.session > session || (prior?.session === session && prior.mode === 'daily')) return;
  const signals = await Promise.all(signalTickers.map((ticker) => loadDchart(ticker, session)));
  const onlyIf = new Headers(existing ? { 'If-Match': existing.httpEtag } : { 'If-None-Match': '*' });
  const written = await env.PORTFOLIO.put(signalKey, JSON.stringify({
    session, mode: 'daily', source: 'VNDIRECT Dchart', signals,
  }), { onlyIf, httpMetadata: { contentType: 'application/json' } });
  if (!written) throw new Error('Concurrent market snapshot update');
}

function expectedVnSession(now) {
  const local = new Date(now + vnOffset);
  if (local.getUTCHours() < 16) local.setUTCDate(local.getUTCDate() - 1);
  while ([0, 6].includes(local.getUTCDay())) local.setUTCDate(local.getUTCDate() - 1);
  return local.toISOString().slice(0, 10);
}

export async function signalPage(env, headers, now = Date.now()) {
  const file = await env.PORTFOLIO.get(signalKey);
  if (file?.size > 16_384) throw new Error('Oversized signals snapshot');
  const report = file ? await file.json() : null;
  const expired = report && report.session < expectedVnSession(now);
  const cards = report ? report.signals.map(({ ticker, close, upper, lower, volumeRatio, signal, reason }) =>
    `<article><h2>${html(ticker)}</h2><p><strong>${expired ? 'Chờ phiên mới' : html(signalLabels[signal])}</strong></p>
    <p>${html(signalReasons[reason])} Khối lượng ${html(new Intl.NumberFormat('vi-VN').format(volumeRatio))}× bình quân.</p>
    <dl><div><dt>Đóng cửa</dt><dd>${vnd.format(close)}</dd></div><div><dt>Đỉnh 20 phiên trước</dt><dd>${vnd.format(upper)}</dd></div><div><dt>Đáy 20 phiên trước</dt><dd>${vnd.format(lower)}</dd></div></dl></article>`).join('') :
    '<p>Chưa có kết quả từ dữ liệu giá thật.</p>';
  const auto = env.DCHART_DAILY_ENABLED === 'true';
  const body = `<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tín hiệu CII và REE · vnstratlab</title><style>
body{margin:0;background:#f3f6f3;color:#172720;font:16px/1.55 system-ui,sans-serif}main{max-width:860px;margin:auto;padding:1.4rem 1rem}
a{color:#305847}h1{font-size:clamp(2rem,6vw,3rem);line-height:1.1}article{background:white;border:1px solid #d5e0d7;border-radius:.8rem;padding:1rem;margin:.9rem 0}
dl{display:flex;gap:1.5rem;flex-wrap:wrap}dd{margin:0;font-weight:650}dt{color:#455b50}
</style><main><nav><a href="/">Kết quả Lab</a> · <a href="/portfolio">Danh mục của tôi</a></nav>
<h1>Tín hiệu CII và REE</h1>
<p>${report ? `Phiên ${html(report.session)} · ${html(report.source)}${report.mode === 'manual' ? ' · kiểm tra một lần' : ''}.` : ''} ${auto ? 'Lịch làm mới đã bật.' : 'Cập nhật tự động chưa bật.'}</p>
${expired ? '<p>Kết quả bên dưới thuộc phiên cũ. Lab chờ dữ liệu mới trước khi hiển thị tín hiệu hiện tại.</p>' : ''}
${cards}
<p>Quy tắc thử nghiệm so sánh giá đóng cửa với đỉnh và đáy đóng cửa của 20 phiên trước. Chỉ đổi trạng thái khi khối lượng vượt 1,5 lần bình quân của cùng 20 phiên.</p>
</main></html>`;
  return new Response(body, { headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' } });
}
