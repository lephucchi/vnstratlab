import { html, vnd } from './ui.mjs';

const key = 'portfolio.json';
const markets = new Set(['HOSE', 'HNX', 'UPCOM']);
const maxBytes = 32_768;
const empty = { cash: 0, participation: 1000, positions: [] };
const layout = '<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">';

function integer(value, max, label, row) {
  const number = Number(value);
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(number) || number > max) {
    throw new InputError(`${row ? `Dòng ${row}: ` : ''}${label} phải là số nguyên từ 0 đến ${max.toLocaleString('vi-VN')}.`);
  }
  return number;
}

class InputError extends Error {}

function positionsFrom(text) {
  const rows = text.split(/\r?\n/).filter((line) => line.trim());
  if (rows.length > 200) throw new InputError('Nhập tối đa 200 vị thế.');
  const seen = new Set();
  return rows.map((line, index) => {
    const row = index + 1;
    const fields = line.split(/[;,\t]/).map((value) => value.trim());
    const [market, ticker, shares, mark, volume] = fields.map((value) => value.toUpperCase());
    if (fields.length !== 5 || !markets.has(market) || !/^[A-Z0-9]{3,10}$/.test(ticker)) {
      throw new InputError(`Dòng ${row}: dùng định dạng sàn, mã, số lượng, giá VND, khối lượng bình quân.`);
    }
    const symbol = `${market}:${ticker}`;
    if (seen.has(symbol)) throw new InputError(`Dòng ${row}: mã ${symbol} đã được nhập.`);
    seen.add(symbol);
    const quantity = integer(shares, 100_000_000, 'Số lượng', row);
    const price = integer(mark, 10_000_000, 'Giá VND', row);
    if (!quantity || !price) throw new InputError(`Dòng ${row}: số lượng và giá phải lớn hơn 0.`);
    return { market, ticker, shares: quantity, mark: price, volume: volume ? integer(volume, 10_000_000_000, 'Khối lượng bình quân', row) : null };
  });
}

function parsePortfolio(fields) {
  const cash = integer(fields.cash, 1_000_000_000_000_000, 'Tiền mặt');
  const percent = fields.percent.trim().replace(',', '.');
  const participation = Math.round(Number(percent) * 100);
  if (!/^\d{1,3}(\.\d{1,2})?$/.test(percent) || participation < 1 || participation > 10_000) {
    throw new InputError('Tỷ lệ tham gia phải từ 0,01% đến 100%.');
  }
  const positions = positionsFrom(fields.rows);
  const equity = positions.reduce((total, entry) => total + entry.shares * entry.mark, cash);
  if (!Number.isSafeInteger(equity)) throw new InputError('Tổng giá trị vượt giới hạn tính toán.');
  return { cash, participation, positions };
}

function fieldsFrom(value, etag) {
  return {
    cash: String(value.cash),
    percent: String(value.participation / 100),
    rows: value.positions.map(({ market, ticker, shares, mark, volume }) => [market, ticker, shares, mark, volume ?? ''].join(',')).join('\n'),
    etag,
  };
}

async function boundedForm(request) {
  if (!request.body) throw new InputError('Thiếu nội dung biểu mẫu.');
  const reader = request.body.getReader();
  const decoder = new TextDecoder();
  let size = 0;
  let body = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxBytes) {
        await reader.cancel();
        throw new InputError('Biểu mẫu quá lớn.');
      }
      body += decoder.decode(value, { stream: true });
    }
    return new URLSearchParams(body + decoder.decode());
  } finally {
    reader.releaseLock();
  }
}

function summary(portfolio) {
  const rows = portfolio.positions.map((position) => {
    const { market, ticker, shares, mark, volume } = position;
    const daily = volume === null ? null : Math.floor(volume * portfolio.participation / 10_000);
    const sessions = daily === null ? 'Thiếu dữ liệu' : (daily ? Math.ceil(shares / daily).toLocaleString('vi-VN') : 'Dưới 1 CP/phiên');
    return `<tr><th scope="row">${html(ticker)}</th><td>${market === 'UPCOM' ? 'UPCoM' : market}</td><td>${shares.toLocaleString('vi-VN')}</td><td>${vnd.format(shares * mark)}</td><td>${sessions}</td></tr>`;
  }).join('');
  const marketValue = portfolio.positions.reduce((total, row) => total + row.shares * row.mark, 0);
  return `<section aria-labelledby="result"><h2 id="result">Kết quả tính thử</h2>
<dl><div><dt>Tiền mặt</dt><dd>${vnd.format(portfolio.cash)}</dd></div><div><dt>Giá trị vị thế</dt><dd>${vnd.format(marketValue)}</dd></div><div><dt>Tổng giá trị</dt><dd>${vnd.format(portfolio.cash + marketValue)}</dd></div></dl>
${rows ? `<div class="scroll"><table><thead><tr><th>Mã</th><th>Sàn</th><th>Số lượng</th><th>Giá trị</th><th>Số phiên ước tính</th></tr></thead><tbody>${rows}</tbody></table></div><p>Số phiên dựa trên khối lượng bạn nhập và tỷ lệ tham gia đã chọn.</p>` : ''}</section>`;
}

function render(fields, portfolio, notice = '', problem = '') {
  return `<!doctype html><html lang="vi">${layout}
<title>Danh mục của tôi · vnstratlab</title><style>
body{font:16px/1.6 system-ui,sans-serif;margin:0;background:#f4f5ef;color:#15201b}main{max-width:900px;margin:auto;padding:2rem 1rem}
a{color:#355e47}h1{font-size:clamp(2rem,7vw,3.5rem);line-height:1.05}h2{font-size:1.3rem}
section,form{background:#fff;border:1px solid #dbe2d9;border-radius:.65rem;padding:1rem;margin:1rem 0}
.grid,dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:1rem}
label{display:block;font-weight:650}textarea,input,button{font:inherit;box-sizing:border-box}
textarea,input{width:100%;padding:.6rem;border:1px solid #78877f;border-radius:.3rem}
textarea{resize:vertical;font:15px/1.5 ui-monospace,monospace}button{cursor:pointer;padding:.5rem .9rem;border:1px solid #355e47;border-radius:.3rem;background:#fff;color:#254535}
button[value="save"]{background:#355e47;color:#fff}.buttons{display:flex;gap:.6rem;flex-wrap:wrap}.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:left;padding:.5rem;border-bottom:1px solid #dbe2d9}
dd{margin:0;font-size:1.25rem;font-weight:700}[role="alert"]{color:#8b2522}[role="status"]{color:#254535}
</style><main><a href="/">Kết quả Lab</a><h1>Danh mục của tôi</h1>
<p>Nhập vị thế, giá và khối lượng bình quân để tính giá trị danh mục và số phiên cần thiết theo giả định thanh khoản của bạn.</p>
${problem ? `<p role="alert">${html(problem)}</p>` : ''}${notice ? `<p role="status">${html(notice)}</p>` : ''}
<form method="post" action="/portfolio">
<input type="hidden" name="etag" value="${html(fields.etag)}"><div class="grid">
<div><label for="cash">Tiền mặt (VND)</label><input id="cash" name="cash" inputmode="numeric" value="${html(fields.cash)}" required></div>
<div><label for="percent">Tỷ lệ tham gia (%)</label><input id="percent" name="percent" inputmode="decimal" value="${html(fields.percent)}" required></div></div>
<p><label for="rows">Vị thế</label><textarea id="rows" name="rows" rows="8" spellcheck="false" aria-describedby="format">${html(fields.rows)}</textarea></p>
<p id="format">Mỗi dòng có 5 cột: sàn, mã, số lượng, giá VND, khối lượng bình quân mỗi phiên. Sàn nhận HOSE, HNX và UPCOM. Để trống cột cuối nếu chưa biết khối lượng.</p>
<div class="buttons"><button name="action" value="preview">Tính thử</button><button name="action" value="save">Lưu vào Lab</button></div></form>
${portfolio ? summary(portfolio) : ''}</main></html>`;
}

export async function portfolioPage(request, env, headers) {
  const url = new URL(request.url);
  const respond = (body, status = 200) => new Response(body, {
    status, headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8' },
  });
  if (request.method === 'GET') {
    const stored = await env.PORTFOLIO.get(key);
    if (stored?.size > maxBytes) throw new Error('Oversized saved portfolio');
    const current = stored ? await stored.json() : empty;
    return respond(render(fieldsFrom(current, stored?.httpEtag ?? ''), current, url.searchParams.has('saved') ? 'Đã lưu danh mục vào Lab.' : ''));
  }
  if (request.method !== 'POST') return new Response(null, { status: 405, headers: { ...headers, Allow: 'GET, POST' } });
  if (request.headers.get('Origin') !== url.origin || request.headers.get('Content-Type')?.split(';')[0] !== 'application/x-www-form-urlencoded') {
    return respond('Nguồn gửi biểu mẫu không hợp lệ.', 403);
  }
  let fields = fieldsFrom(empty, '');
  try {
    const params = await boundedForm(request);
    fields = { cash: params.get('cash') ?? '', percent: params.get('percent') ?? '', rows: params.get('rows') ?? '', etag: params.get('etag') ?? '' };
    const action = params.get('action');
    if (fields.etag && !/^"[^"\s]{1,128}"$/.test(fields.etag)) throw new InputError('Phiên bản danh mục không hợp lệ. Hãy tải lại trang.');
    const portfolio = parsePortfolio(fields);
    if (action === 'preview') return respond(render(fields, portfolio, 'Kết quả tính thử. Thay đổi chưa được lưu.'));
    if (action !== 'save') throw new InputError('Thao tác không hợp lệ.');
    const body = JSON.stringify(portfolio);
    if (new TextEncoder().encode(body).byteLength > maxBytes) throw new InputError('Danh mục quá lớn.');
    const onlyIf = new Headers(fields.etag ? { 'If-Match': fields.etag } : { 'If-None-Match': '*' });
    if (!(await env.PORTFOLIO.put(key, body, { onlyIf, httpMetadata: { contentType: 'application/json' } }))) {
      return respond(render(fields, portfolio, '', 'Danh mục đã thay đổi ở phiên khác. Hãy sao chép phần nhập, tải lại trang rồi nhập lại các thay đổi cần thiết.'), 409);
    }
    return new Response(null, { status: 303, headers: { ...headers, Location: '/portfolio?saved=1' } });
  } catch (error) {
    if (!(error instanceof InputError)) throw error;
    return respond(render(fields, null, '', error.message), 400);
  }
}
