"""Drive the standalone Blood patch reader with the existing 2,000 v9 cases in one process."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from standalone_cases import Standalone
from git_cases import ROOT, lexer, load

DRIVER=r'''namespace conductor
pub fn main() {
    provide { std.sys.Host, std.os.Libc, Codec } {
        let rules = compile_rules()
        defer release_rules(rules)
        try {
            let cases = std.sys.Fs.read_text("patches.jsonl")?
            for line in cases.split("\n") {
                if line != "" {
                    let patch = text(parsed(line))
                    std.sys.Stdio.write_out("${array(patch_flags(rules,patch,""))}\n")?
                }
            }
        } catch { _ => std.os.exit(2) }
    }
}
'''


def run(work):
    with tempfile.TemporaryDirectory(dir=work,prefix="patch-") as d,tempfile.TemporaryDirectory(dir="/private/tmp") as out:
        tmp=Path(d)
        for file in (work/"src").iterdir():
            if file.name=="lib": shutil.copytree(file,tmp/"lib")
            elif file.suffix in [".blood",".c",".h"]: shutil.copy2(file,tmp)
        (tmp/"main.blood").write_text(DRIVER)
        # The installer shares config and tool names with the launch module.
        launch=tmp/"launch.blood"
        launch.write_text(launch.read_text().split("fn installed(args:",1)[0])
        base=Path(out)
        runner=Standalone(work,base)
        test=tmp/"patches"
        env=dict(HOME=str(work/"home"),TMPDIR=str(work/"tmp"),CLANG_MODULE_CACHE_PATH=str(work/"clang"),
                 BLOOD_OFFLINE="1",PATH="/usr/bin:/bin:/usr/sbin:/sbin")
        subprocess.run([work/"compiler/blood","build","conductor.main","--release","--offline","-o",test],
                       cwd=tmp,check=True,env=env)
        shutil.copy2(test,runner.bin/"patches")
        reference=load("reference",ROOT).report
        corpus=[]
        class Corpus:
            @staticmethod
            def quality_flags(patch):
                corpus.append(patch)
                return reference.quality_flags(patch)
        # Use the exact generator without replacing any generated input or assertion.
        import contextlib,io
        with contextlib.redirect_stdout(io.StringIO()):
            lexer(reference,Corpus)
        (base/"patches.jsonl").write_text("".join(json.dumps(p)+"\n" for p in corpus))
        reply=runner(base,{"HOME":out},["patches"])
        assert reply.returncode==0 and not reply.stderr,reply.stderr
        lines=iter(reply.stdout.splitlines())
        class Replay:
            @staticmethod
            def quality_flags(patch):
                return json.loads(next(lines))
        lexer(reference,Replay)
        assert next(lines,None) is None


if __name__=="__main__":
    run(Path(sys.argv[1]).resolve())
