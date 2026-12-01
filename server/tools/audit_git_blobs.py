"""Ограниченный audit blobs в refs Git; не выводит значения и не гарантирует отсутствия секретов."""
import collections, hashlib, io, re, subprocess, tempfile, zipfile, zlib
from pathlib import Path

patterns = {
 'github': re.compile(rb'\b(?:gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{30,})\b'),
 'aws': re.compile(rb'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
 'private_key': re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----'),
 'jwt': re.compile(rb'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{12,}\b'),
 'credential_url': re.compile(rb'(?i)\b(?:postgres(?:ql)?|mysql|https?)://[^\s/@:]{1,100}:[^\s/@]{1,200}@[^\s/]+'),
 'bearer': re.compile(rb'(?i)\bbearer\s+([A-Za-z0-9_+/.=-]{24,})'),
 'assignment': re.compile(rb'(?i)\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|client[_-]?secret|password|passwd|token)["\']?\s*[:=]\s*["\']?([A-Za-z0-9_+/=.-]{16,})'),
}
args=['git','rev-list','--objects','--all']
objs=subprocess.check_output(args).splitlines(); ids=[x.split(b' ',1)[0].decode() for x in objs]
input_file = tempfile.TemporaryFile()
input_file.write(('\n'.join(ids)+'\n').encode()); input_file.seek(0)
p=subprocess.Popen(['git','cat-file','--batch'],stdin=input_file,stdout=subprocess.PIPE)
counts=collections.Counter(); found={}; zipped=pdf=0; zcount=0; pcount=0

def scan(data, oid, source):
 for name, rx in patterns.items():
  for m in rx.finditer(data):
   v=m.group(1) if m.lastindex else m.group(0)
   digest=hashlib.sha256(v).hexdigest()[:12]
   key=(name,digest)
   found.setdefault(key, set()).add((oid,source))

# Используем временный список, чтобы не блокировать два pipe при больших наборах.
for oid in ids:
 header=p.stdout.readline().split(); typ=header[1].decode(); size=int(header[2]); data=p.stdout.read(size); p.stdout.read(1)
 if typ!='blob': continue
 counts['blobs']+=1; counts['raw_bytes']+=size
 scan(data,oid,'raw')
 if data.startswith(b'PK\x03\x04'):
  zipped+=1
  try:
   with zipfile.ZipFile(io.BytesIO(data)) as z:
    for info in z.infolist():
     if info.is_dir(): continue
     if info.file_size>64*1024*1024: counts['zip_skipped_size']+=1; continue
     try: scan(z.read(info),oid,'zip'); zcount+=1
     except (OSError,NotImplementedError,RuntimeError,zipfile.BadZipFile): counts['zip_errors']+=1
  except (OSError,zipfile.BadZipFile): counts['zip_errors']+=1
 if data.startswith(b'%PDF'):
  pdf+=1
  for m in re.finditer(rb'\bstream\r?\n(.*?)\r?\nendstream',data,re.S):
   try:
    obj=zlib.decompressobj(); unpacked=obj.decompress(m.group(1),64*1024*1024+1)
    if len(unpacked)>64*1024*1024 or obj.unconsumed_tail: counts['pdf_skipped_size']+=1; continue
    scan(unpacked,oid,'pdf_zlib'); pcount+=1
   except zlib.error: counts['pdf_nondecompressed_streams']+=1
if p.wait(): raise SystemExit('git cat-file завершился с ошибкой')
input_file.close()
print('OBJECTS',len(ids),'BLOBS',counts['blobs'],'BYTES',counts['raw_bytes'],'ZIP_BLOBS',zipped,'ZIP_MEMBERS',zcount,'PDF_BLOBS',pdf,'PDF_DECOMPRESSED_STREAMS',pcount)
print('EXCLUSIONS',dict((k,v) for k,v in counts.items() if k not in {'blobs','raw_bytes'}))
by_type = collections.Counter(name for name, _ in found)
print('UNIQUE_CANDIDATES_BY_TYPE', dict(sorted(by_type.items())))
print('ВНИМАНИЕ: шаблонный поиск не является гарантией; бинарные и кодированные данные исследованы частично.')
