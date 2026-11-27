// Project snapshots for the New job sheet: a picked folder becomes a
// .tar.gz (files at the archive root, like Duet's snapshots), named by its
// sha256 so the coordinator can check what arrived and skip re-uploads.
// Built in the browser with CompressionStream; no dependencies.

export interface Snapshot {
  name: string;            // the folder's name
  sha256: string;
  body: Uint8Array;        // the .tar.gz
  files: number;
  rawBytes: number;
  skipped: number;         // files left out (caches, environments, VCS)
}

/** Folders that are rebuilt on the node or never needed there. */
const SKIP_DIRS = new Set(['.git', '.hg', '.svn', '.venv', 'venv', 'env', 'node_modules', '__pycache__', '.mypy_cache',
  '.pytest_cache', '.ruff_cache', '.ipynb_checkpoints', '.idea', '.vscode', 'outputs', 'wandb', '.DS_Store']);
const SKIP_FILES = new Set(['.DS_Store', 'Thumbs.db']);
/** Firestore carries the snapshot in ~0.9 MB chunks; keep projects to code and small assets. */
export const MAX_SNAPSHOT_BYTES = 30 * 1024 * 1024;

const enc = new TextEncoder();

function header(path: string, size: number, mtime: number): Uint8Array<ArrayBuffer> {
  const h = new Uint8Array(512);
  const put = (s: string, off: number, len: number) => h.set(enc.encode(s).subarray(0, len), off);
  const octal = (n: number, len: number) => n.toString(8).padStart(len - 1, '0') + '\0';
  let name = path, prefix = '';
  if (enc.encode(path).length > 100) {   // ustar: split long paths at a slash into prefix (≤155) + name (≤100)
    const at = [...path.matchAll(/\//g)].map((m) => m.index!).reverse()
      .find((i) => enc.encode(path.slice(i + 1)).length <= 100 && enc.encode(path.slice(0, i)).length <= 155);
    if (at === undefined) throw new Error(`Path too long for a snapshot: ${path}`);
    prefix = path.slice(0, at); name = path.slice(at + 1);
  }
  put(name, 0, 100);
  put(octal(0o644, 8), 100, 8);
  put(octal(0, 8), 108, 8);
  put(octal(0, 8), 116, 8);
  put(octal(size, 12), 124, 12);
  put(octal(Math.floor(mtime / 1000), 12), 136, 12);
  put('        ', 148, 8);                // checksum is computed with this field as spaces
  h[156] = 0x30;                        // '0' regular file
  put('ustar\0', 257, 6);
  put('00', 263, 2);
  put(prefix, 345, 155);
  const sum = h.reduce((a, b) => a + b, 0);
  put(sum.toString(8).padStart(6, '0') + '\0 ', 148, 8);
  return h;
}

const skip = (rel: string) => {
  const parts = rel.split('/');
  return parts.slice(0, -1).some((p) => SKIP_DIRS.has(p)) || SKIP_FILES.has(parts[parts.length - 1]);
};

/** Files from an <input webkitdirectory>; paths are relative to the picked folder. */
export async function buildSnapshot(files: FileList | File[]): Promise<Snapshot> {
  const list = Array.from(files);
  if (!list.length) throw new Error('The folder is empty.');
  const root = (list[0].webkitRelativePath || list[0].name).split('/')[0];
  const kept: [string, File][] = [];
  let skipped = 0, rawBytes = 0;
  for (const f of list) {
    const rel = (f.webkitRelativePath || f.name).split('/').slice(1).join('/') || f.name;
    if (skip(rel)) { skipped++; continue; }
    kept.push([rel, f]); rawBytes += f.size;
  }
  kept.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));   // stable order: same folder, same sha256
  const chunks: BlobPart[] = [];
  for (const [rel, f] of kept) {
    chunks.push(header(rel, f.size, 0));   // mtime 0 so re-picking an unchanged folder dedupes
    chunks.push(f);
    const pad = (512 - (f.size % 512)) % 512;
    if (pad) chunks.push(new Uint8Array(pad));
  }
  chunks.push(new Uint8Array(1024));      // two zero blocks end the archive
  const gz = new Blob(chunks).stream().pipeThrough(new CompressionStream('gzip'));
  const body = new Uint8Array(await new Response(gz).arrayBuffer());
  if (body.length > MAX_SNAPSHOT_BYTES) {
    throw new Error(`The snapshot is ${(body.length / 1048576).toFixed(0)} MB compressed; the limit is ${MAX_SNAPSHOT_BYTES / 1048576} MB. Leave datasets out and download them in the job.`);
  }
  const digest = await crypto.subtle.digest('SHA-256', body);
  const sha256 = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
  return { name: root, sha256, body, files: kept.length, rawBytes, skipped };
}
