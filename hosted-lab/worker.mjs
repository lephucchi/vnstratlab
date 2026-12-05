import { portfolioPage } from './portfolio.mjs';
import { scheduledSignals, signalPage } from './signals.mjs';
import { html, vnd } from './ui.mjs';

const headers = {
  'Cache-Control': 'private, no-store',
  'X-Content-Type-Options': 'nosniff',
  'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
};
const titles = { short: 'Ngắn hạn', medium: 'Trung hạn', long: 'Dài hạn' };

function page(snapshot) {
  const books = snapshot.books.map((book) => `<tr><th scope="row">${html(titles[book.book])}</th>
<td>${html(book.date)}</td><td>${vnd.format(book.equity)}</td><td>${vnd.format(book.cash_available)}</td>
<td>${vnd.format(book.positions_value)}</td></tr>`).join('');
  const selections = snapshot.selections.map((row) => `<li><strong>${html(titles[row.horizon])}</strong>
${row.status === 'selected' ? 'Đã chọn chiến lược' : 'Giữ benchmark S17'} · Phần vốn benchmark ${html(Math.round(row.benchmark_weight * 100))}%</li>`).join('');
  return `<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lab riêng · vnstratlab</title><style>
body{font:16px/1.6 system-ui,sans-serif;background:#f4f5ef;color:#15201b;margin:0}main{max-width:900px;margin:auto;padding:2rem 1rem}
h1{font-size:clamp(2rem,7vw,4rem);line-height:1.05;margin-bottom:.75rem}h2{font-size:1.25rem;margin-top:2rem}
a{color:#355e47}.flag{border-left:4px solid #8e6736;padding:.5rem 1rem;background:#f4ebda}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse;background:#fff;white-space:nowrap}th,td{padding:.6rem 1rem;text-align:left;border-bottom:1px solid #e0e4db}
</style><main><nav aria-label="Lab"><a href="https://lephucchi.github.io/vnstratlab/">Trang giới thiệu</a> · <a href="/portfolio">Danh mục của tôi</a> · <a href="/signals">Tín hiệu CII và REE</a></nav><h1>Lab riêng</h1>
<p class="flag">Dữ liệu giả lập. Kết quả danh mục bên dưới là mô phỏng benchmark S17.</p>
<p>Mốc cập nhật ${html(snapshot.through)} · ${html(snapshot.trials)} trial đã chạy</p>
<h2>Danh mục giả lập</h2><div class="scroll"><table><thead><tr><th>Khung</th><th>Phiên</th><th>Tổng vốn</th><th>Tiền khả dụng</th><th>Giá trị vị thế</th></tr></thead><tbody>${books}</tbody></table></div>
<h2>Kết quả chọn chiến lược tại mốc cập nhật</h2><ul>${selections}</ul></main></html>`;
}

export default {
  async fetch(request, env, ctx) {
    const email = (await ctx.access?.getIdentity())?.email;
    if (!email || email.toLowerCase() !== env.OWNER_EMAIL?.trim().toLowerCase()) {
      return new Response('Cần đăng nhập Cloudflare Access.', { status: 403, headers });
    }
    const path = new URL(request.url).pathname;
    if (path === '/portfolio') {
      try {
        return await portfolioPage(request, env, headers);
      } catch {
        return new Response('Không tải được danh mục.', { status: 503, headers });
      }
    }
    if (request.method !== 'GET') {
      return new Response(null, { status: 405, headers: { ...headers, Allow: 'GET' } });
    }
    if (path === '/signals') {
      try {
        return await signalPage(env, headers);
      } catch {
        return new Response('Không tải được tín hiệu thị trường.', { status: 503, headers });
      }
    }
    if (path !== '/') return new Response(null, { status: 404, headers });
    try {
      const object = await env.LAB.get('private-lab/latest.json');
      if (!object || object.size > 128_000) {
        return new Response('Chưa có bản cập nhật Lab hợp lệ.', { status: 503, headers });
      }
      const snapshot = await object.json();
      if (snapshot.source !== 'synthetic' || !Array.isArray(snapshot.books) || !Array.isArray(snapshot.selections)) {
        return new Response('Bản cập nhật Lab không hợp lệ.', { status: 503, headers });
      }
      return new Response(page(snapshot), { headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' } });
    } catch {
      return new Response('Không tải được dữ liệu Lab.', { status: 503, headers });
    }
  },
  scheduled: scheduledSignals,
};
