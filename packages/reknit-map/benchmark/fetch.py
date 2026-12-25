"""Download source-only public fixtures. No checkout scripts or installation."""
import io,json,sys,urllib.request,zipfile
from pathlib import Path
out=Path(sys.argv[1])
for case in json.loads(Path(__file__).with_name('cases.json').read_text()):
    repo,sha=case['repo'],case['sha']
    raw=urllib.request.urlopen(f'https://codeload.github.com/{repo}/zip/{sha}',timeout=40).read(12000000)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if z.comment.decode()!=sha: raise ValueError('Unexpected commit')
        base=out/repo.split('/')[1]
        base.mkdir(parents=True,exist_ok=False)
        for e in z.infolist():
            if e.is_dir() or e.file_size>1000000:continue
            f=base/e.filename.split('/',1)[1]
            if not f.resolve().is_relative_to(base.resolve()) or f.suffix not in ['.ts','.js','.py'] and f.name!='.gitignore':continue
            f.parent.mkdir(parents=True,exist_ok=True)
            f.write_bytes(z.read(e))
