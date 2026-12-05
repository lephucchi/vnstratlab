import { html, vnd } from './ui.mjs';

const key = 'portfolio.json';
const markets = ['HOSE', 'HNX', 'UPCOM'];
const names = ['ticker', 'market', 'boughtOn', 'cost', 'shares', 'mark', 'reviewBelow', 'target', 'volume'];
const blank = Object.fromEntries(names.map((name) => [name, name === 'market' ? 'HOSE' : '']));
const empty = { cash: 0, participation: 1000, positions: [] };
const maxRows = 200;
const maxBytes = 64 * 1024;
const moneyLimit = 1_000_000_000_000;
class InputError extends Error {}

function integer(value, max, label, minimum = 0) {
  const number = Number(value);
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(number) || number > max || number < minimum) {
    throw new InputError(`${label} phải là số nguyên từ ${minimum} đến ${max.toLocaleString('vi-VN')}.`);
  }
  return number;
}

function parsePortfolio(fields) {
  const cash = integer(fields.cash, 1_000_000_000_000_000, 'Tiền mặt');
  const rate = fields.percent.trim().replace(',', '.');
  const participation = Math.round(Number(rate) * 100);
  if (!/^\d{1,3}(\.\d{1,2})?$/.test(rate) || participation < 1 || participation > 10_000) {
    throw new InputError('Tỷ lệ tham gia thanh khoản phải từ 0,01% đến 100%.');
  }
  const today = new Date(Date.now() + 7 * 3_600_000).toISOString().slice(0, 10);
  const positions = fields.rows.flatMap((record, index) => {
    if (names.every((name) => name === 'market' || !record[name].trim())) return [];
    const label = `Khoản ${index + 1}`;
    const ticker = record.ticker.trim().toUpperCase();
    if (!/^[A-Z0-9]{3,10}$/.test(ticker) || !markets.includes(record.market)) {
      throw new InputError(`${label}: hãy nhập mã cổ phiếu và chọn sàn.`);
    }
    const boughtOn = record.boughtOn || null;
    if (boughtOn) {
      const date = new Date(`${boughtOn}T00:00:00Z`);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(boughtOn) || !Number.isFinite(date.valueOf()) ||
          date.toISOString().slice(0, 10) !== boughtOn || boughtOn > today) {
        throw new InputError(`${label}: ngày mua phải là ngày hợp lệ và không sau hôm nay.`);
      }
    }
    const optional = (name, max, fieldLabel, minimum = 1) => record[name].trim()
      ? integer(record[name].trim(), max, `${label} · ${fieldLabel}`, minimum)
      : null;
    const reviewBelow = optional('reviewBelow', 10_000_000, 'Giá xem lại');
    const target = optional('target', 10_000_000, 'Giá mục tiêu');
    if (reviewBelow !== null && target !== null && reviewBelow >= target) {
      throw new InputError(`${label}: giá xem lại phải thấp hơn giá mục tiêu.`);
    }
    return [{
      ticker, market: record.market, boughtOn, reviewBelow, target,
      cost: optional('cost', moneyLimit, 'Số tiền đã mua', 0),
      shares: optional('shares', 100_000_000, 'Số cổ phiếu'),
      mark: optional('mark', 10_000_000, 'Giá hiện tại'),
      volume: optional('volume', 10_000_000_000, 'Khối lượng bình quân', 0),
    }];
  });
  const total = positions.reduce((value, row) => value + (row.shares ?? 0) * (row.mark ?? 0), cash);
  if (!Number.isSafeInteger(total)) throw new InputError('Tổng giá trị vượt giới hạn tính toán.');
  return { cash, participation, positions };
}

function fieldsFrom(value, etag) {
  return {
    cash: String(value.cash),
    percent: String(value.participation / 100),
    rows: value.positions.map((entry) => Object.fromEntries(names.map((name) => [name, String(entry[name] ?? '')]))),
    etag,
  };
}

function readFields(params) {
  const columns = names.map((name) => params.getAll(name));
  if (columns[0].length > maxRows || !columns.every((column) => column.length === columns[0].length)) {
    throw new InputError('Số khoản hoặc định dạng biểu mẫu không hợp lệ.');
  }
  // An older tab still displays the CSV editor. Reload it before replacing holdings.
  if (params.has('rows') || params.get('format') !== 'holdings') {
    throw new InputError('Trang đã được cập nhật. Hãy tải lại danh mục trước khi sửa.');
  }
  return {
    cash: params.get('cash') ?? '', percent: params.get('percent') ?? '', etag: params.get('etag') ?? '',
    rows: columns[0].map((_, i) => Object.fromEntries(names.map((name, j) => [name, columns[j][i]]))),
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

function followUp({ mark, reviewBelow, target }) {
  if (mark == null) return 'Cập nhật giá hiện tại';
  if (reviewBelow != null && mark <= reviewBelow) return 'Chạm ngưỡng xem lại vị thế';
  if (target != null && mark >= target) return 'Đạt mốc mục tiêu';
  return 'Tiếp tục theo dõi';
}

function result({ cash, participation, positions }) {
  if (!positions.length) {
    return `<section class="summary"><h2>Tổng quan</h2><p>Tiền mặt <strong>${vnd.format(cash)}</strong></p><p>Thêm cổ phiếu đang giữ để theo dõi từng khoản.</p></section>`;
  }
  let value = 0, priced = 0, cost = 0, recorded = 0;
  const cards = positions.map((row) => {
    const current = row.shares != null && row.mark != null ? row.shares * row.mark : null;
    if (current !== null) { value += current; priced += 1; }
    if (row.cost != null) { cost += row.cost; recorded += 1; }
    const profit = current !== null && row.cost != null ? current - row.cost : null;
    const rate = profit !== null && row.cost > 0 ? new Intl.NumberFormat('vi-VN', { style: 'percent', maximumFractionDigits: 1, signDisplay: 'exceptZero' }).format(profit / row.cost) : '';
    const daily = row.volume != null ? Math.floor(row.volume * participation / 10_000) : null;
    const sessions = daily === null || row.shares == null ? '' :
      (daily > 0 ? `Thanh khoản ước tính: ${Math.ceil(row.shares / daily)} phiên` : 'Thanh khoản ước tính dưới 1 CP/phiên');
    return `<article class="card"><h3>${html(row.ticker)} <small>${row.market === 'UPCOM' ? 'UPCoM' : html(row.market)}</small></h3>
<p class="signal">${followUp(row)}</p><dl class="metrics">
<div><dt>Ngày mua</dt><dd>${row.boughtOn ? html(row.boughtOn.split('-').reverse().join('/')) : 'Chưa ghi'}</dd></div>
<div><dt>Tiền đã mua</dt><dd>${row.cost != null ? vnd.format(row.cost) : 'Chưa ghi'}</dd></div>
<div><dt>Giá trị hiện tại</dt><dd>${current !== null ? vnd.format(current) : 'Cần giá và số CP'}</dd></div>
<div><dt>Lãi/lỗ chưa thực hiện</dt><dd>${profit !== null ? `${profit > 0 ? '+' : ''}${vnd.format(profit)} ${rate}` : 'Chưa đủ dữ liệu'}</dd></div></dl>
${sessions ? `<p class="muted">${sessions}</p>` : ''}</article>`;
  }).join('');
  return `<section class="summary" id="result"><h2>Kết quả theo dõi</h2>
<dl class="metrics"><div><dt>Tiền mặt</dt><dd>${vnd.format(cash)}</dd></div>
<div><dt>Vốn đã ghi nhận</dt><dd>${vnd.format(cost)} <small>${recorded}/${positions.length} khoản</small></dd></div>
<div><dt>${priced === positions.length ? 'Tổng tài sản' : 'Tài sản đã định giá'}</dt><dd>${vnd.format(cash + value)} <small>${priced}/${positions.length} khoản</small></dd></div></dl>
<p class="muted">Trạng thái dựa trên giá và các mốc bạn nhập. Lãi/lỗ chưa tính cổ tức hoặc phí bán.</p>
<div class="cards">${cards}</div></section>`;
}

function field(index, name, label, value, type = 'text', inputmode = '') {
  const id = `holding-${index}-${name}`;
  return `<div><label for="${id}">${label}</label><input id="${id}" name="${name}" type="${type}" ${inputmode ? `inputmode="${inputmode}"` : ''} value="${html(value)}"></div>`;
}

function holding(row, index) {
  const extra = row.reviewBelow || row.target || row.volume;
  return `<fieldset class="holding"><legend>Khoản ${index + 1}${row.ticker ? ` · ${html(row.ticker.toUpperCase())}` : ''}</legend>
<div class="grid">${field(index, 'ticker', 'Mã cổ phiếu', row.ticker)}
<div><label for="market-${index}">Sàn</label><select name="market" id="market-${index}">${markets.map((market) => `<option ${market === row.market ? 'selected' : ''} value="${market}">${market === 'UPCOM' ? 'UPCoM' : market}</option>`).join('')}</select></div>
${field(index, 'boughtOn', 'Ngày mua', row.boughtOn, 'date')}
${field(index, 'cost', 'Tiền đã mua (VND)', row.cost, 'text', 'numeric')}
${field(index, 'shares', 'Số cổ phiếu đang giữ', row.shares, 'text', 'numeric')}
${field(index, 'mark', 'Giá hiện tại mỗi CP (VND)', row.mark, 'text', 'numeric')}</div>
<details ${extra ? 'open' : ''}><summary>Mốc theo dõi và thanh khoản</summary><div class="grid">
${field(index, 'reviewBelow', 'Giá cần xem lại (VND/CP)', row.reviewBelow, 'text', 'numeric')}
${field(index, 'target', 'Giá mục tiêu (VND/CP)', row.target, 'text', 'numeric')}
${field(index, 'volume', 'Khối lượng bình quân (CP/phiên)', row.volume, 'text', 'numeric')}</div></details>
<button class="subtle" name="action" value="remove:${index}" formnovalidate>Bỏ khoản này khỏi biểu mẫu</button></fieldset>`;
}

function render(fields, portfolio, notice = '', problem = '') {
  const rows = fields.rows.length ? fields.rows : [blank];
  return `<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Danh mục của tôi · vnstratlab</title><style>
:root{color:#172720;background:#f3f6f3;font:16px/1.55 system-ui,sans-serif}body{margin:0}main{max-width:980px;margin:auto;padding:1.5rem 1rem 4rem}
a{color:#305847}h1{font-size:clamp(2rem,7vw,3.6rem);line-height:1.08;margin:.5rem 0}h2{font-size:1.3rem;margin:.2rem 0 .8rem}h3{margin:0;font-size:1.08rem}
p{margin:.6rem 0}.muted,small{color:#455b50}small{font-size:.8rem;font-weight:500}
.summary,form{background:#fff;border:1px solid #d5e0d7;border-radius:1rem;padding:clamp(.9rem,3vw,1.4rem);margin:1rem 0}
.grid,.metrics,.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,13rem),1fr));gap:.75rem 1rem}
.metrics{margin:.5rem 0}.card{border:1px solid #d5e0d7;border-radius:.55rem;padding:.8rem}.card .metrics{grid-template-columns:1fr 1fr}
dd{margin:0;font-weight:650}dt{font-size:.88rem;color:#455b50}.signal{color:#244c39;background:#e7f2e9;display:inline-block;border-radius:.32rem;padding:.2rem .48rem;font-weight:650}
.holding{margin:1rem 0;border:1px solid #cddbd1;border-radius:.65rem;padding:.75rem;min-width:0}legend,label{font-weight:650}
label{display:block}input,select,button{font:inherit;box-sizing:border-box}input,select{width:100%;padding:.55rem;border:1px solid #72867b;border-radius:.35rem;background:#fff;color:inherit}
summary,button{cursor:pointer}details{margin:.8rem 0}details[open]>summary{margin-bottom:.6rem}.buttons{display:flex;gap:.6rem;flex-wrap:wrap}
button{padding:.48rem .75rem;border:1px solid #305847;border-radius:.35rem;background:#fff;color:#234333}button[value="save"]{background:#305847;color:#fff}
.subtle{font-size:.88rem;border-color:#becdc3}[role="alert"]{color:#8b2522}[role="status"]{color:#254535}
</style><main><a href="/">Kết quả Lab</a><h1>Danh mục của tôi</h1>
<p>Ghi lại tiền mặt và cổ phiếu bạn đang nắm giữ. Mỗi lần mua có thể nhập thành một khoản riêng.</p>
${problem ? `<p role="alert">${html(problem)}</p>` : ''}${notice ? `<p role="status">${html(notice)}</p>` : ''}
${portfolio ? result(portfolio) : ''}
<form method="post" action="/portfolio">
<input type="hidden" name="format" value="holdings"><input type="hidden" name="etag" value="${html(fields.etag)}">
<h2>Cập nhật tài sản</h2><label for="cash">Tiền mặt còn lại (VND)</label><input id="cash" name="cash" inputmode="numeric" value="${html(fields.cash)}" required>
<p class="muted">Nhập mã, ngày mua và số tiền đã bỏ ra. Khi có số cổ phiếu và giá hiện tại, Lab sẽ tính giá trị và lãi/lỗ.</p>
${rows.map(holding).join('')}
<details><summary>Giả định thanh khoản chung</summary><label for="percent">Tỷ lệ khối lượng có thể giao dịch (%)</label><input id="percent" name="percent" inputmode="decimal" value="${html(fields.percent)}"></details>
<div class="buttons"><button name="action" value="add" formnovalidate>+ Thêm khoản mua</button><button name="action" value="preview">Xem kết quả theo dõi</button><button name="action" value="save">Lưu danh mục</button></div></form></main></html>`;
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
    return respond(render(fieldsFrom(current, stored?.httpEtag ?? ''), current, url.searchParams.has('saved') ? 'Đã lưu danh mục.' : ''));
  }
  if (request.method !== 'POST') return new Response(null, { status: 405, headers: { ...headers, Allow: 'GET, POST' } });
  if (request.headers.get('Origin') !== url.origin || request.headers.get('Content-Type')?.split(';')[0] !== 'application/x-www-form-urlencoded') {
    return respond('Nguồn gửi biểu mẫu không hợp lệ.', 403);
  }
  let fields = fieldsFrom(empty, '');
  try {
    const params = await boundedForm(request);
    fields = readFields(params);
    const action = params.get('action') ?? '';
    if (fields.etag && !/^"[^"\s]{1,128}"$/.test(fields.etag)) throw new InputError('Phiên bản danh mục không hợp lệ. Hãy tải lại trang.');
    if (action === 'add') {
      if (fields.rows.length >= maxRows) throw new InputError(`Nhập tối đa ${maxRows} khoản.`);
      fields.rows.push(blank);
      return respond(render(fields, null, 'Đã thêm một khoản trống vào biểu mẫu.'));
    }
    if (/^remove:\d+$/.test(action)) {
      const row = Number(action.slice(7));
      if (row >= fields.rows.length) throw new InputError('Không tìm thấy khoản trong biểu mẫu.');
      fields.rows.splice(row, 1);
      return respond(render(fields, null, 'Đã bỏ khoản khỏi biểu mẫu. Lưu danh mục để áp dụng.'));
    }
    const portfolio = parsePortfolio(fields);
    if (action === 'preview') return respond(render(fields, portfolio, 'Đây là kết quả tính thử. Thay đổi chưa được lưu.'));
    if (action !== 'save') throw new InputError('Thao tác không hợp lệ.');
    const body = JSON.stringify(portfolio);
    if (new TextEncoder().encode(body).byteLength > maxBytes) throw new InputError('Danh mục quá lớn.');
    const onlyIf = new Headers(fields.etag ? { 'If-Match': fields.etag } : { 'If-None-Match': '*' });
    if (!(await env.PORTFOLIO.put(key, body, { onlyIf, httpMetadata: { contentType: 'application/json' } }))) {
      return respond(render(fields, portfolio, '', 'Danh mục đã thay đổi ở phiên khác. Hãy ghi lại phần vừa sửa và tải lại trang.'), 409);
    }
    return new Response(null, { status: 303, headers: { ...headers, Location: '/portfolio?saved=1' } });
  } catch (error) {
    if (!(error instanceof InputError)) throw error;
    return respond(render(fields, null, '', error.message), 400);
  }
}
