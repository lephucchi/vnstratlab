import { html } from './ui.mjs';

const engineReportKey = 'engine-selection.json';
const horizons = { short: 'Ngắn hạn', medium: 'Trung hạn', long: 'Dài hạn' };
const reasons = {
  'no trials passed gate 1': 'Chưa trial nào qua Gate 1 (DSR, PBO và số kỳ tối thiểu).',
  'insufficient S17 benchmark periods': 'Chưa đủ số kỳ để so với benchmark S17.',
  'insufficient varying common returns': 'Chưa đủ kỳ có lợi suất chung và biến động.',
  'SPA did not establish an edge over S17': 'Kiểm định SPA chưa xác nhận lợi thế so với S17.',
  'no models survived MCS': 'Không còn chiến lược sau bước MCS.',
};

function percent(value) {
  return new Intl.NumberFormat('vi-VN', { style: 'percent', maximumFractionDigits: 1 }).format(value);
}

function valid(report) {
  return report?.kind === 'vnstratlab_engine_selection' && report.version === 1 &&
    report.mode === 'executable' && Array.isArray(report.tickers) &&
    Array.isArray(report.selections) && report.selections.length === 3 &&
    Object.keys(horizons).every((horizon) => report.selections.some((row) =>
      row.horizon === horizon && ['selected', 'hold_benchmark'].includes(row.status) &&
      Array.isArray(row.strategies)));
}

function card(row) {
  const selected = row.status === 'selected' && row.strategies.length > 0;
  const leading = selected ? row.strategies.filter((strategy) => strategy.weight === row.strategies[0].weight) : [];
  const label = selected
    ? leading.map((strategy) => html(strategy.strategy_id)).join(' · ')
    : 'Giữ benchmark S17';
  const evidence = `${html(row.gate1_count)}/${html(row.trial_count)} trial qua Gate 1`;
  const spa = row.spa_pvalue == null ? '' : ` · SPA p = ${html(row.spa_pvalue)}`;
  const forward = row.forward_periods === 0
    ? '<p class="muted">Chưa có kỳ kiểm chứng sau khi đăng ký trial.</p>'
    : `<p class="muted">${html(row.forward_periods)} kỳ sau đăng ký trial.</p>`;
  const allocations = selected
    ? `<details><summary>Toàn bộ tỷ trọng engine chọn</summary><ul>${row.strategies.map((strategy) =>
        `<li>${html(strategy.strategy_id)} · ${percent(strategy.weight)}</li>`).join('')}</ul></details>`
    : '';
  return `<article><h2>${horizons[row.horizon]}</h2><p class="decision">${label}</p>
<p>${selected ? 'Chiến lược có tỷ trọng cao nhất trong nhóm được chọn.' : (reasons[row.reason] || 'Engine trả về benchmark.')}</p>
<p>${evidence}${spa} · Tỷ trọng S17 ${percent(row.benchmark_weight)}</p>${forward}${allocations}</article>`;
}

export async function signalPage(env, headers) {
  const object = await env.PORTFOLIO.get(engineReportKey);
  if (object?.size > 32_768) throw new Error('Oversized engine report');
  const candidate = object ? await object.json() : null;
  const report = valid(candidate) ? candidate : null;
  const cards = report ? Object.keys(horizons).map((horizon) => card(
    report.selections.find((row) => row.horizon === horizon),
  )).join('') : '<p>Chưa có kết quả chọn chiến lược từ engine cho phạm vi này.</p>';
  const source = report?.source === 'yahoo' ? 'Yahoo Finance' : report?.source;
  const summary = report ? `<p>${report.tickers.map(html).join(' · ')} · Dữ liệu đến ${html(report.market_through)} · Chạy ngày ${html(report.asof)}</p>
<p class="muted">Nguồn ${html(source)} · ${html(report.engine_version)} · Chế độ executable · Bản chạy một lần.</p>` : '';
  return new Response(`<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chiến lược theo khung · vnstratlab</title><style>
body{margin:0;background:#f3f6f3;color:#172720;font:16px/1.55 system-ui,sans-serif}main{max-width:880px;margin:auto;padding:1.4rem 1rem}a{color:#305847}
h1{font-size:clamp(2rem,6vw,3rem);line-height:1.1}article{background:#fff;border:1px solid #d5e0d7;border-radius:.8rem;padding:1rem;margin:.9rem 0}
h2{font-size:1.15rem;margin:.1rem 0}.decision{font-size:1.2rem;font-weight:700}.muted{color:#455b50}
</style><main><nav><a href="/">Kết quả Lab</a> · <a href="/portfolio">Danh mục của tôi</a></nav>
<h1>Chiến lược theo khung</h1>${summary}${cards}
<p class="muted">Kết quả áp dụng cho nhóm mã đã chạy. Benchmark S17 chia đều trong nhóm đó.</p>
</main></html>`, { headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' } });
}
