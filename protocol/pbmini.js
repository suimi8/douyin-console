'use strict';
/** 极简 protobuf 解码 (只需要取 field 3 的 varint 和 field 4 的 string)。 */
'use strict';

function readVarint(b, i) {
  let r = 0, s = 0;
  for (;;) {
    if (i >= b.length) return [r, i];
    const c = b[i++];
    r += (c & 0x7f) * Math.pow(2, s);
    if (!(c & 0x80)) return [r, i];
    s += 7;
    if (s > 63) return [r, i];
  }
}

function pbDecode(buf, depth) {
  const out = {};
  depth = depth || 0;
  if (depth > 6) return out;
  let i = 0;
  while (i < buf.length) {
    let key;
    [key, i] = readVarint(buf, i);
    const field = key >>> 3;
    const wire = key & 7;
    if (wire === 0) {
      let v; [v, i] = readVarint(buf, i);
      out[field] = v;
    } else if (wire === 2) {
      let len; [len, i] = readVarint(buf, i);
      if (len < 0 || i + len > buf.length) break;
      const sub = buf.slice(i, i + len);
      i += len;
      const printable = sub.length > 0 &&
        Array.prototype.every.call(sub, c => c >= 0x20 && c < 0x7f);
      if (printable) out[field] = sub.toString('utf8');
      else out[field] = pbDecode(sub, depth + 1);
    } else if (wire === 5) {
      i += 4;
    } else if (wire === 1) {
      i += 8;
    } else {
      break;
    }
  }
  return out;
}

module.exports = { pbDecode, readVarint };
