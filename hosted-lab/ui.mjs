export const vnd = new Intl.NumberFormat('vi-VN', { style: 'currency', currency: 'VND' });

export function html(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[char]);
}
