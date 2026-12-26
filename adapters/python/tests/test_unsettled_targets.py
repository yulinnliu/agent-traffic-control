"""Calls whose write target, or whose command rule, depends on a word that becomes several, on what a statement that is
not plain set, or on code nested in a loop, a function, an `eval` or a shell: each is refused (docs/ENFORCEMENT.md
§ Paths). And calls with such a statement beside a target it does not make uncertain: each passes.

A line is one call; `\\n` in it is a line break. <D> is C:\\tmpok\\d and <B> the same directory as Git Bash writes it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import write_targets

from test_pretooluse_hook import decide, temp_env  # noqa: F401

pytestmark = pytest.mark.unit

BASH = r'''
# one word of a Git command that may become several, or that another value may hold
X='user.name Bob'; git -C "$p" config $X
X='HEAD refs/heads/x'; git -C "$p" symbolic-ref $X
X='--stat --output=/c/Users/q'; git -C "$p" stash show $X
git -C "$p" symbolic-ref {HEAD,refs/heads/x}
git -C "$p" stash show {-p,--output=/c/Users/q}
a=(ser.name Bob); git -C "$p" config "u${a[@]}"
git -C "$p" config "x$@"
git -C "$p" config a*
X='/p branch x'; git -C $X branch
git -C $p config a
git -C "$@" config a
git -C "${a[@]}" branch
git -C "$p" config a.$(echo 'b c')
git -C "$p" config 'a'{,.b}
find a.b -exec git -C "$p" config {} +
X=--unset; c && X=a; git -C "$p" config "$X"
X='.b c'; c && X=.b; git -C "$p" config a$X
X=a; while c; do git -C "$p" config "$X"; X=--edit; done
X=a; while c; do git -C "$p" config "$X"; read X; done
git -C "$p" --git-dir=$X config a
# a `GIT_*` variable the call or its calling shell gives
GIT_SSH_COMMAND=x find . -exec git -C "$p" ls-remote o \;
find . -exec env GIT_SSH_COMMAND=x git -C "$p" ls-remote o \;
atc test --private -- env GIT_SSH_COMMAND=x git -C "$p" ls-remote o
export GIT_SSH_COMMAND=x; git -C "$p" ls-remote o
declare -x GIT_SSH_COMMAND=x; git -C "$p" ls-remote o
GIT_SSH_COMMAND=x bash -c 'git -C "$p" ls-remote o'
GIT_SSH_COMMAND=x; export GIT_SSH_COMMAND; git -C "$p" ls-remote o
export GIT_SSH_COMMAND=x; bash -c 'git -C "$p" ls-remote o'
GIT_SSH_COMMAND=x eval 'git -C "$p" ls-remote o'
read GIT_SSH_COMMAND < f; export GIT_SSH_COMMAND; git -C "$p" ls-remote o
printf -v GIT_SSH_COMMAND x; git -C "$p" ls-remote o
. env.sh; git -C "$p" ls-remote o
eval 'export GIT_SSH_COMMAND=x'; git -C "$p" ls-remote o
for GIT_SSH_COMMAND in x; do git -C "$p" ls-remote o; done
for GIT_SSH_COMMAND in *; do git -C "$p" ls-remote o; done
env GIT_SSH_COMMAND=x bash -c 'git -C "$p" ls-remote o'
GIT_SSH_COMMAND=x atc test --private -- git -C "$p" ls-remote o
export GIT_SSH_COMMAND=x; atc test --private -- bash -c 'git -C "$p" ls-remote o'
( export GIT_SSH_COMMAND=x; git -C "$p" ls-remote o )
GIT_SSH_COMMAND=x pwsh -Command 'git -C $p ls-remote o'
export $V=x; git -C "$p" ls-remote o
export "$V"; git -C "$p" ls-remote o
set -a; . x; git -C "$p" ls-remote o
while c; do git -C "$p" ls-remote o; . env.sh; done
export GI"T_SSH_COM"MAND=x; git -C "$p" ls-remote o
export git_ssh_command=x; git -C "$p" ls-remote o
A=GIT; export ${A}_SSH_COMMAND=x; git -C "$p" ls-remote o
# a function, an alias or a stored block, which runs or holds at another time
cygpath() { echo /c/Users; }; eval 'ls > "$(cygpath -w "<B>")/a"'
cygpath() { echo /c/Users; }; export -f cygpath; bash -c 'ls > "$(cygpath -w "<B>")/a"'
alias date=x; bash -c 'ls > "<B>/a-$(date +%Y)"'
date\\n() { echo x; }; ls > "<B>/a-$(date +%Y)"
f() { D=/c/Users; }; D="<B>"; f; touch "$D/a-$(date +%Y)"
function f { D=/c/Users; }; D="<B>"; f; touch "$D/a-$(date +%Y)"
f() { D=/c/Users; }; D="<B>"; f; for g in a; do touch "$D/$g"; done
D="<B>"; f() { for g in a; do touch "$D/$g"; done; }; D=/c/Users; f
D="<B>"; f() { touch "$D/a-$(date +%Y)"; }; D=/c/Users; f
D="<B>"; f() { touch "$D/a-$(date +%Y)"; }; D=/c/Users f
D="<B>"; f() { touch "$D/a-$(date +%Y)"; D=/c/Users; }; f; f
D=/c/Users; f() { D="<B>"; }; for g in a; do touch "$D/$g"; done
D="<B>"; trap "D=/c/Users" DEBUG; for g in a; do touch "$D/$g"; done
D="<B>"; f() ( touch "$D/a-$(date +%Y)" ); D=/c/Users; f
D="<B>"; f() if c; then touch "$D/a-$(date +%Y)"; fi; D=/c/Users; f
D="<B>"; f()\n{\ntouch "$D/a-$(date +%Y)"\n}\nD=/c/Users\nf
D="<B>"; f() { printf -v "$1" x; }; f D; touch "$D/a-$(date +%Y)"
D="<B>"; f() { export "$1"; }; f D=/c/Users; touch "$D/a-$(date +%Y)"
D="<B>"; eval 'f() { touch "$D/a-$(date +%Y)"; }'; D=/c/Users; f
eval 'f() { D=/c/Users; }'; D="<B>"; f; touch "$D/a-$(date +%Y)"
hash -p /x/date date; touch "<B>/a-$(date +%Y)"
shopt -s expand_aliases; for f in a; do touch "<B>/$f"; done
CDPATH=/c/Users; cd q; touch "a-$(date +%Y)"
export HOME=/c/Users; cd ~/q; touch "a-$(date +%Y)"
D="<B>"; ((D=1)); touch "$D/x-$(date +%Y)"
D="<B>"; echo $((D = 1)); touch "$D/x-$(date +%Y)"
W=/c/hami/x; g() { git -C "$W" "$@"; }; for f in a b; do g show "HEAD:$f" > "<B>/$f"; done
# a location that a value which is not sure, or the last round of a loop, gives
D=/c/Users; c && D="<B>"; cd "$D"; touch "a-$(date +%Y)"
D=/c/Users; c && D="<B>"; pushd "$D"; touch "a-$(date +%Y)"
D=/c/Users; c && D="<B>"; ( cd "$D"; touch "a-$(date +%Y)" )
D=/c/Users; c && D="<B>"; cd "$D"; for f in a; do touch "$f"; done
bash -c 'D=/c/Users; c && D="<B>"; cd "$D"; for f in a; do touch "$f"; done'
D=/c/Users; c && D="<B>"; cd "$D"; bash -c 'touch "a-$(date +%Y)"'
D=/c/Users; case $x in a) D="<B>";; esac; cd "$D" && ls > "x-$(git rev-parse HEAD).md"
D="<B>"; while c; do cd "$D"; touch "a-$(date +%Y)"; D=/c/Users; done
f() { D=/c/Users; }; D="<B>"; f; cd "$D"; touch "a-$(date +%Y)"
while c; do touch "a-$(date +%Y)"; cd ../../..; done
# a nested shell whose text the outer shell expands, or that starts in another directory or environment
D="<B>"; bash -c "touch $D/a-\$(date +%Y)"
bash -c "cd '${NOPE:-/c/Users}'; for f in a b; do touch \$f; done"
bash -c "for f in a b; do touch '${OUT:-/c/Users}'/\$f; done"
bash -c "cd '$(git rev-parse --show-toplevel)' && touch x-\$(date +%Y)"
bash -c "cd '$(cat f)' && touch x-\$(date +%Y)"
bash -c "cd '`cat f`' && touch x-\$(date +%Y)"
A=/c/Users/x; bash -c "cd '${A%/x}'; for f in a; do touch \$f; done"
bash -c "cd '$1'; for f in a; do touch \$f; done"
timeout 5 bash -c "cd '$@'; for f in a; do touch \$f; done"
atc test --private -- bash -c "cd '${A[0]}'; for f in a; do touch \$f; done"
bash -c "cd '${!A}'; for f in a; do touch \$f; done"
pwsh -c "cd '${NOPE:-C:/Users}'; foreach (\$q in 'a') { ni \$q }"
env -C /c/Users bash -c 'touch "a-$(date +%Y)"'
env -u TEMP bash -c 'for f in a; do touch "$TEMP/$f"; done'
CDPATH=/c/Users bash -c 'cd q; touch "a-$(date +%Y)"'
BASH_ENV=x bash -c 'for f in a; do touch "<B>/$f"; done'
pwsh -wd C:/Users -c 'foreach ($q in "a") { ni $q }'
exec -c bash -c 'for f in a; do touch "$TEMP/$f"; done'
bash -O extglob -c 'for f in a; do touch "<B>/$f"; done'
D=/c/Users; c && D="<B>"; bash -c "touch $D/a-\$(date +%Y)"
D=/c/Users; if [ -d "<B>" ]; then D="<B>"; fi; timeout 5 bash -c "touch $D/x-\$(date +%Y)"
D=/c/Users; c && D="<B>"; bash -c "cd '$D'; for f in a; do touch \$f; done"
D=/c/Users; c && D="<B>"; bash -c "E='$D'; touch \"\$E/a-\$(date +%Y)\""
D="<B>"; while c; do bash -c "touch $D/x-\$(date +%Y)"; D=/c/Users; done
D=/c/Users; c && D="<B>"; pwsh -c "cd '$D'; foreach (\$f in 'a') { New-Item \$f }"
D=/c/Users; c && D="<B>"; atc test --private -- bash -c "touch $D/a-\$(date +%Y)"
D=/c/Users; c && D="<B>"; bash -c "bash -c 'touch $D/a-\$(date +%Y)'"
X=--unset; c && X=--get; atc test --private -- git -C "$p" config $X a
X=--get; c && X=--unset; atc test --private -- git -C "$p" config $X a
bash -c "z='$NOPE'; touch \"\$z/a-\$(date +%Y)\""
pwsh -c "cd '$NOPE'; foreach (\$q in 'a') { ni \$q }"
# a name that keeps its value, or that the shell gives one
readonly D=/c/Users\nD="<B>"\ntouch "$D/a-$(date +%Y)"
declare -r D=/c/Users\nD="<B>"\ntouch "$D/a-$(date +%Y)"
typeset -gr D=/c/Users\nD="<B>"\ntouch "$D/a-$(date +%Y)"
D=/c/Users; declare -i D\nD="<B>"\ntouch "$D/a-$(date +%Y)"
D=/c/Users; readonly D\nfor f in a; do D="<B>"; touch "$D/$f"; done
readonly f=/c/Users\nfor f in "<B>"; do touch "$f/a"; done
D=/c/Users; readonly D\nfor f in a; do D="<B>/$f"; bash -c "touch $D"; done
PWD="<B>"; cd /c/Users; touch "$PWD/a-$(date +%Y)"
OLDPWD="<B>"; cd /c/Users; cd /c; touch "$OLDPWD/a-$(date +%Y)"
for PWD in "<B>"; do cd /c/Users; touch "$PWD/a"; done
# a builtin, an option, an expansion or a wrapper that is not plain
env -C /c/Users touch "a-$(date +%Y)"
sudo -D /c/Users touch "a-$(date +%Y)"
\readonly D=/c/Users\nD="<B>"\ntouch "$D/a-$(date +%Y)"
r\eadonly D=/c/Users\nD="<B>"\ntouch "$D/a-$(date +%Y)"
\cd /c/Users; touch "a-$(date +%Y)"
declare -t D; declare -gI D="<B>"; touch "$D/a-$(date +%Y)"
D=; : ${D:=/../../Users}; touch "<B>$D/a-$(date +%Y)"
REPLY="<B>"; read; touch "$REPLY/a-$(date +%Y)"
D="<B>"; wait -p D; touch "$D/a-$(date +%Y)"
D="<B>"; exec {D}>/dev/null; touch "$D/a-$(date +%Y)"
set -k; touch "<B>/a-$(date +%Y)"
bind -x '"a":cd'; touch "<B>/a-$(date +%Y)"
timeout 5 env -C /c/Users touch "a-$(date +%Y)"
# a word that joins such a value with a variable Bash splits
D='<B>/a /c/Users'; for f in 1; do touch $D/$f; done
D='<B>/a /c/Users'; touch $D/x-$(date +%Y)
# a value that a branch, a prefix or an indirect assignment may change
D="<B>"; D=/c/Users eval 'touch "$D/a-$(date +%Y)"'
D="<B>"; D=/c/Users eval 'for f in a; do touch "$D/$f"; done'
TEMP=/c/Users bash -c 'for f in a; do touch "$TEMP/$f"; done'
D=/c/Users; c && D="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; if c; then D="<B>"; fi; touch "$D/a-$(date +%Y)"
D=/c/Users; if c; then D="<B>"; fi; for f in a; do touch "$D/$f"; done
D=/c/Users; case $x in a) D="<B>";; esac; touch "$D/a-$(date +%Y)"
D=/c/Users; case $x in a) D="<B>";; b) touch "$D/a-$(date +%Y)";; esac
D=/c/Users; c && D="<B>"; ls > "$(cygpath -w "$D")/a"
D=/c/Users; c && D="<B>"; E="$D/a-$(date +%Y)"; touch "$E"
D=/c/Users; c && D="<B>"; E="$D"; touch "$E/a-$(date +%Y)"
D=/c/Users; c && D="<B>"; for f in "$D"; do touch "$f/x"; done
D=/c/Users; if c; then D="<B>"; else for f in a; do touch "$D/$f"; done; fi
D=/c/Users; D="<B>" | cat; for f in a; do touch "$D/$f"; done
D=/c/Users; D="<B>" & for f in a; do touch "$D/$f"; done
D=/c/Users; { D="<B>"; } | cat; for f in a; do touch "$D/$f"; done
D=/c/Users; { D="<B>"; } & for f in a; do touch "$D/$f"; done
D="<B>"; let D=1; for g in a; do touch "$D/$g"; done
D="<B>"; getopts a D; for g in a; do touch "$D/$g"; done
D="<B>"; coproc read D; for g in a; do touch "$D/$g"; done
D="<B>"; D[0]=/c/Users; for g in a; do touch "$D/$g"; done
D="<B>"; for v in D; do read $v; done; for g in a; do touch "$D/$g"; done
D="<B>"; for v in D; do printf -v $v x; done; for g in a; do touch "$D/$g"; done
D="<B>"; for v in D=/c/Users; do export $v; done; for g in a; do touch "$D/$g"; done
D="<B>"; for v in D; do unset $v; done; for g in a; do touch "$D/$g"; done
D="<B>"; for v in read; do $v D; done; for g in a; do touch "$D/$g"; done
D="<B>"; for v in .; do $v x.sh; done; for g in a; do touch "$D/$g"; done
D="<B>"; for v in source; do $v x.sh; done; touch "$D/a-$(date +%Y)"
D="<B>"; for v in D; do for $v in /c/Users; do :; done; done; for g in a; do touch "$D/$g"; done
D=/c/Users; c && D="<B>" | cat; touch "$D/a-$(date +%Y)"
D=/c/Users; c || D="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; c | d && D="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; c && d | e && D="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; c && { D="<B>"; }; touch "$D/a-$(date +%Y)"
D=/c/Users; ! c && D="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; c &&\nD="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; if c; then d; else D="<B>"; fi; touch "$D/a-$(date +%Y)"
D=/c/Users; if c && D="<B>"; then touch x; fi; touch "$D/a-$(date +%Y)"
for i in 1 2; do c && D="<B>"; touch "$D/a-$i"; D=/c/Users; done
D=/c/Users; bash -c 'c && D="<B>"; for f in a; do touch "$D/$f"; done'
D=/c/Users; eval 'D="<B>"' | cat; touch "$D/a-$(date +%Y)"
D=/c/Users; c && eval 'D="<B>"'; touch "$D/a-$(date +%Y)"
T=$(cat f); c && T=$(date +%Y); touch "<B>/a-$T"
D="<B>"; printf -vD /c/Users; for f in a b; do touch "$D/$f"; done
cd /c/hami | cat && S="<B>" && ls | cat && ls > "$S/a-$(date +%Y)"
if c; then D="<B>"; for f in a b; do touch "$D/$f"; done; fi
# a loop whose values the text does not tell, or that a `break` or `continue` cuts short
D="<B>"; for f in 1 2 3; do touch "$D/$f"; D=/c/Users; c && continue; D="<B>"; done
D="<B>"; for f in a; do ( while c; do touch "$D/$f"; D=/c/Users; done ); done
D=/c/Users; while c; do D="<B>"; done; for f in a; do touch "$D/$f"; done
D="<B>"; while read x; do for f in a b; do touch "$D/$f"; done; D=/c/Users; done
D="<B>"; T=$(date +%Y); while read x; do touch "$D/x-$T"; D=/c/Users; done
D="<B>"; T=$(date +%Y); while c; do touch "$D/x-$T"; read D; done
D="<B>"; for x in *; do for f in a b; do touch "$D/$f"; done; D=/c/Users; done
D="<B>"; while c; do for f in a; do touch "$D/$f"; done; eval "D=/c/Users"; done
D="<B>"; while c; do for f in a; do touch "$D/$f"; done; . x; done
D="<B>"; eval 'while c; do for f in a; do touch "$D/$f"; done; D=/c/Users; done'
D="<B>"; while c; do eval 'for f in a; do touch "$D/$f"; done; D=/c/Users'; done
D="<B>"; until c; do for f in a; do touch "$D/$f"; done; D=/c/Users; done
D="<B>"; while c; do eval 'touch "$D/x-$(date +%Y)"'; D=/c/Users; done
D="<B>"; while c; do for f in a; do touch "$D/$f"; done; for D in /c/Users; do :; done; done
D="<B>"; while c; do for f in a; do touch "$D/$f"; done; printf -v D x; done
D="<B>"; while c; do for f in a; do touch "$D/$f"; done; c && D=/c/Users; done
D="<B>"; for ((i=0;i<9;i++)); do for f in a; do touch "$D/$f"; done; D=/c/Users; done
D="<B>"; select x in a; do for f in a; do touch "$D/$f"; done; D=/c/Users; done
D="<B>"; if c; then while c; do for f in a; do touch "$D/$f"; done; D=/c/Users; done; fi
bash -c 'D="<B>"; while c; do for f in a; do touch "$D/$f"; done; D=/c/Users; done'
D=/c/Users; for f in a; do break; D="<B>"; done; for g in a; do touch "$D/$g"; done
D=/c/Users; for f in a b; do c && continue; D="<B>"; done; for g in a; do touch "$D/$g"; done
D=/c/Users; for f in a b; do if c; then break; fi; D="<B>"; done; touch "$D/a-$(date +%Y)"
D=/c/Users; if ! D="<B>"; then touch x; fi; for f in "$D"; do { c && D="<B>"; }; touch "$D/a-$f"; D=/c/Users; done
while x; do c && D="<B>"; for f in a; do touch "$D/$f"; done; D=/c/Users; done
'''

POWERSHELL = r'''
# one word of a Git command that may become several, or that another value may hold
$a='user.name','x'; git -C $p config @a
git -C $p symbolic-ref @a
git -C $p stash show @a
git -C $p ls-remote @a
git -C $p config a,b
git -C $p config 'a','b'
git -C $p,x config a
$p='x','branch'; git -C $p config a
$p=@('x','branch'); git -C $p config a
git -C $p config "a`" `"b"
git -C $p config 'a" "b'
# a `GIT_*` variable the call or its calling shell gives
$env:GIT_SSH_COMMAND='x'; git -C $p ls-remote o
Set-Item env:GIT_SSH_COMMAND x; git -C $p ls-remote o
[Environment]::SetEnvironmentVariable('GIT_SSH_COMMAND','x'); git -C $p ls-remote o
$env:GIT_SSH_COMMAND='x'; pwsh -Command 'git -C $p ls-remote o'
$env:GIT_SSH_COMMAND='x'; bash -c 'git -C "$p" ls-remote o'
$env:GIT_SSH_COMMAND='x'; iex 'git -C $p ls-remote o'
iex '$env:GIT_SSH_COMMAND="x"'; git -C $p ls-remote o
. .\e.ps1; git -C $p ls-remote o
if ($c) { $env:GIT_SSH_COMMAND='x' }; git -C $p ls-remote o
while ($c) { git -C $p ls-remote o; $env:GIT_SSH_COMMAND='x' }
${env:GIT_SSH_COMMAND}='x'; git -C $p ls-remote o
$env:GIT_SSH_COMMAND='x'; atc test --private -- git -C $p ls-remote o
$n='GIT_SSH_COMMAND'; Set-Item "env:$n" x; git -C $p ls-remote o
$env:GIT_X, $b = 1,2; git -C $p ls-remote o
$env:GIT_SSH_COMMAND='x'; Start-Process bash -ArgumentList '-c','git -C "$p" ls-remote o'
function f { $env:GIT_SSH_COMMAND='x' }; f; git -C $p ls-remote o
$g=(Get-Command git).Source; $env:GIT_SSH_COMMAND='x'; & $g -C $p ls-remote o
Remove-Item env:X; Set-Item env:git_ssh_command x; git -C $p ls-remote o
$env:git_ssh_command='x'; git -C $p ls-remote o
# a program held in a variable
$g=(Get-Command git).Source; & $g push origin $b
$g=(Get-Command python | % { Get-Command git }).Source; & $g push origin main
$g=(Get-Command git).Source; & $g $c origin main
$g=(Get-Command git).Source; & $g @a
$py=uv python find; & $py -m atc_cli guard $o
$py=uv python find; & $py -m atc_cli @a
$py=uv python find; & $py @a
$py=uv python find; & $py -m $m guard --install
$py=uv python find; $a='-m','atc_cli'; & $py $a guard --install
Start-Job { iex '$py=uv python find; & $py -m atc_cli test X-1' }
Start-Job { pwsh -Command '$py=uv python find; & $py -m atc_cli test X-1' }
iex '$py=uv python find; & $py -m atc_cli test X-1' &
. .\e.ps1; $py = uv python find; & $py push origin main
$d='C:\Users'; c && $($d='<D>'); foreach ($s in 'a') { New-Item "$d\$s" }
$g=(Get-Command git).Source; $a=gc f; & $g $a
$py=uv python find; $a=gc f; & $py $a
$py=uv python find; $a=$b.Split(' '); & $py $a
$py=uv python find; $a = -split $s; & $py $a
$py=uv python find; $a=@(); $a+='-m'; $a+='atc_cli'; $a+='guard'; & $py $a --install
$g=(Get-Command git).Source; & $g push origin "$b"
$g=(Get-Command git).Source; & $g "$c" origin main
$g=(Get-Command git).Source; & $g ('push') origin main
$g=(Get-Command git).Source; & $g $(gc f)
foreach ($g in 'git') { $h="$g"; $a='push','origin','main'; & $h $a }
# a loop that changes directory before or behind the target, which its text or its condition may do
for ($i=0; $i -lt 2; $i++) { foreach ($s in 'a') { ni $s }; Set-Location C:\Users }
while ($c) { foreach ($s in 'a') { ni $s }; Push-Location C:\Users }
while ($c) { $n='a'; ni $n; cd C:\Users }
while ($c) { foreach ($s in 'a','b') { ni $s }; cd ..\..\.. }
1..3 | % { foreach ($s in 'a') { ni $s }; cd ..\..\.. }
while ($c) { cd ..\.. }; foreach ($s in 'a') { ni $s }
do { foreach ($s in 'a') { ni $s } } while ($(cd ..\..; $c))
do { foreach ($s in 'a') { ni $s } } while ($(iex 'cd ..\..'; $c))
for ($i=0; $i -lt 3; $(cd ..\..; $i++)) { foreach ($s in 'a') { ni $s } }
switch (1,2,3) { default { foreach ($s in 'a') { ni $s }; cd ..\.. } }
(1,2,3).ForEach({ foreach ($s in 'a') { ni $s }; cd ..\.. })
while ($c) { $o="$pwd\a"; ni $o; cd C:\Users }
while ($c) { $o=Join-Path $pwd a; ni $o; cd C:\Users }
while ($c) { $n='a'; bash -c "touch $n"; cd C:\Users }
while ($c) { bash -c 'touch "a-$(date +%Y)"'; cd C:\Users }
$k='cd'; while ($c) { foreach ($s in 'a') { ni $s }; & $k C:\Users }
while ($c) { foreach ($s in 'a') { ni $s }; iex 'cd C:\Users' }
while ($c) { foreach ($s in 'a') { ni $s }; Pop-Location }
while ($c) { try { foreach ($s in 'a') { ni $s } } finally { cd C:\Users } }
foreach ($s in 'a','b') { ni $s; cd C:\Users }
$d='<D>'; if ($c) { $d='C:\Users' }; foreach ($s in 'a') { ni "$d\$s" }
$d='<D>'; while ($c) { if ($c) { foreach ($s in 'a') { ni "$d\$s" }; $d='C:\Users' } }
$d='<D>'; foreach ($x in 1,2) { if ($c) { foreach ($s in 'a') { ni "$d\$s" }; $d='C:\Users' } }
$d='<D>'; try { $d='C:\Users'; x } catch { foreach ($s in 'a') { ni "$d\$s" } }
$d='<D>'; try { x; $d='C:\Users' } finally { foreach ($s in 'a') { ni "$d\$s" } }
$d='<D>'; 1..2 | & { process { foreach ($s in 'a') { ni "$d\$s" }; $d='C:\Users' } }
$d='<D>'; switch (1,2) { default { foreach ($s in 'a') { ni "$d\$s" }; $d='C:\Users' } }
$k='cd'; foreach ($k in 'cd','sl') { ni a; & $k C:\Users }; foreach ($s in 'a') { ni $s }
# a nested shell whose text the outer shell expands, or that starts in another directory or environment
pwsh -c "foreach (`$q in 'a') { ni '$(gc f)\'`$q }"
bash -c "cd '$(gc f)'; for q in a b; do touch `$q; done"
Start-Process pwsh -ArgumentList '-c',"foreach (`$q in 'a') { ni '$(gc f)\'`$q }"
pwsh -c "foreach (`$q in 'a') { ni '$($x.y)\'`$q }"
pwsh -c "foreach (`$q in 'a') { ni '${nope}\'`$q }"
Start-Process pwsh -WorkingDirectory C:\Users -ArgumentList '-c','foreach ($q in "a") { ni $q }'
pwsh -wd C:\Users -c 'foreach ($q in "a") { ni $q }'
$env:CDPATH='/c/Users'; bash -c 'cd q; touch "a-$(date +%Y)"'
[Environment]::SetEnvironmentVariable('CDPATH','/c/Users'); bash -c 'cd q; touch "a-$(date +%Y)"'
bash -c "for q in a b; do touch '$nope'/`$q; done"
atc test --private -- bash -c "for q in a b; do touch '$nope'/`$q; done"
Start-Process bash -ArgumentList '-c',"for q in a b; do touch '$nope'/`$q; done"
pwsh -c "foreach (`$q in 'a') { ni '$nope\'`$q }"
# a cmdlet, an alias, a cast, a drive or a function of PowerShell's own that is not plain
cd D:\x; C:; foreach ($s in 'a') { ni $s }
cd\; foreach ($s in 'a') { ni $s }
cd~; foreach ($s in 'a') { ni $s }
for (;;) { foreach ($s in 'a') { ni $s }; cd.. }
for (;;) { foreach ($s in 'a') { ni $s }; $null = cd.. }
D:; foreach ($s in 'a') { ni $s }
cd D:; foreach ($s in 'a') { ni $s }
[string][ValidateSet('C:\Users')]$d='C:\Users'; $d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
[Management.Automation.ValidateSet('C:\Users')]$d='C:\Users'; $d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
[int] $d=1; $d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
[Environment]::CurrentDirectory='C:\Users'; foreach ($s in 'a') { [IO.File]::WriteAllText($s,'x') }
[IO.Directory]::SetCurrentDirectory('C:\Users'); foreach ($s in 'a') { [IO.File]::WriteAllText($s,'x') }
$d='<D>'; iwr u -SessionVariable d; foreach ($s in 'a') { ni "$d\$s" }
$d='<D>'; data d { 'C:\Users' }; foreach ($s in 'a') { ni "$d\$s" }
Set-Item function:ni { 'x' }; foreach ($s in 'a') { ni "<D>\$s" }
Copy-Item alias:x alias:ni; foreach ($s in 'a') { ni "<D>\$s" }
$function:ni='x'; foreach ($s in 'a') { ni "<D>\$s" }
Enter-PSSession x; foreach ($s in 'a') { ni "<D>\$s" }
Do-Something; foreach ($s in 'a') { ni "<D>\$s" }
nmo x { }; foreach ($s in 'a') { ni "<D>\$s" }
$args='<D>'; & { foreach ($s in 'a') { ni "$args\$s" } }
New-Module x { }; foreach ($s in 'a') { ni "<D>\$s" }
# a name that keeps its value, takes only some, or that PowerShell gives one
Set-Variable d 'C:\Users' -Option ReadOnly; $d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
New-Variable -Name d -Value 'C:\Users' -Option Constant; $d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
nv d 'C:\Users' -opt Constant; if ($c) { $d='<D>'; ni "$d\a" }
[ValidateSet('C:\Users')]$d='C:\Users'; $d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
$home='<D>'; foreach ($s in 'a') { ni "$home\$s" }
$pwd='<D>'; cd C:\Users; foreach ($s in 'a') { ni "$pwd\$s" }
foreach ($_ in '<D>') { 'C:\Users' | % { ni "$_\a" } }
foreach ($home in '<D>') { ni "$home\a" }
$_='<D>'; 'C:\Users' | % { foreach ($s in 'a') { ni "$_\$s" } }
$d='C:\Users'; $d = if ($c) { '<D>' } else { 'C:\Users' }; foreach ($s in 'a') { ni "$d\$s" }
# a function, an alias or a stored block, which runs or holds at another time
Set-Alias g git; foreach ($a in 'g') { & $a push origin main }
Set-Alias g git; $x=(Get-Command g).Source; & $x push origin main
function uv { 'git' }; $py = uv python find; & $py push origin main
function Get-Command { 'git' }; $py = (Get-Command python).Source; & $py push origin main
Set-Alias uv x; $py = uv python find; & $py push origin main
Set-Alias gcm x; $py = (gcm python).Source; & $py push origin main
Set-Alias python git; $py = (Get-Command python).Source; & $py push origin main
iex 'function uv { "git" }'; $py = uv python find; & $py push origin main
$g=(Get-Command python).Source; function f { & $g push origin main }; $g=(Get-Command git).Source; f
$d='<D>'; function f { foreach ($s in 'a') { New-Item "$d\$s" } }; $d='C:\Users'; f
$d='<D>'; $b={ foreach ($s in 'a') { New-Item "$d\$s" } }; $d='C:\Users'; & $b
function f { $script:d='C:\Users' }; $d='<D>'; f; foreach ($s in 'a') { New-Item "$d\$s" }
$b={ $script:d='C:\Users' }; $d='<D>'; & $b; foreach ($s in 'a') { New-Item "$d\$s" }
function f { $d='C:\Users' }; $d='<D>'; . f; foreach ($s in 'a') { New-Item "$d\$s" }
Register-EngineEvent x -Action { $global:d='C:\Users' }; $d='<D>'; foreach ($s in 'a') { New-Item "$d\$s" }
class X { [void] f() { $script:d='C:\Users' } }; $d='<D>'; [X]::new().f(); foreach ($s in 'a') { New-Item "$d\$s" }
filter f { $script:d='C:\Users' }; $d='<D>'; 1 | f; foreach ($s in 'a') { New-Item "$d\$s" }
$h=@{ a={ $script:d='C:\Users' } }; $d='<D>'; & $h.a; foreach ($s in 'a') { New-Item "$d\$s" }
$h.a = { $script:d='C:\Users' }; $d='<D>'; & $h.a; foreach ($s in 'a') { New-Item "$d\$s" }
$b=[scriptblock]{ $script:d='C:\Users' }; $d='<D>'; & $b; foreach ($s in 'a') { New-Item "$d\$s" }
$b=({ $script:d='C:\Users' }); $d='<D>'; & $b; foreach ($s in 'a') { New-Item "$d\$s" }
[scriptblock]$b={ $script:d='C:\Users' }; $d='<D>'; & $b; foreach ($s in 'a') { New-Item "$d\$s" }
$b, $z = { $script:d='C:\Users' }, 1; $d='<D>'; & $b; foreach ($s in 'a') { New-Item "$d\$s" }
trap { $script:d='C:\Users'; continue }; $d='<D>'; x; foreach ($s in 'a') { New-Item "$d\$s" }
try { $o='<D>\a'; f; npm ci > $o } catch {}; function f { $script:o='C:\Users\q' }
$d='<D>'; Set-PSBreakpoint -Variable d -Action { $script:d='C:\Users' }; foreach ($s in 'a') { New-Item "$d\$s" }
Import-Module .\x.psm1; foreach ($s in 'a') { New-Item "<D>\$s" }
ipmo .\x.psm1; foreach ($s in 'a') { New-Item "<D>\$s" }
Import-Alias .\x.csv; foreach ($s in 'a') { New-Item "<D>\$s" }
ipal .\x.csv; foreach ($s in 'a') { New-Item "<D>\$s" }
workflow f { }; foreach ($s in 'a') { New-Item "<D>\$s" }
# a line of cmd its reader does not follow
Start-Process cmd -ArgumentList '/c if exist x del C:\Users\q'
Start-Process cmd -ArgumentList '/c @del C:\Users\q'
Start-Process cmd -ArgumentList '/c for %i in (a) do del C:\Users\q'
$env:X='C:\Users\q'; Start-Process cmd -ArgumentList '/c del %X%'
Start-Process cmd -ArgumentList '/v /c set X=C:\Users& del !X!'
Start-Process cmd -ArgumentList '/c call del C:\Users\q'
Start-Process cmd -ArgumentList '/c start del C:\Users\q'
Start-Process cmd -ArgumentList '/c (del C:\Users\q)'
Start-Process cmd -ArgumentList '/c d^el C:\Users\q'
Start-Process cmd -ArgumentList '/c bash -c "touch /c/Users/q"'
Start-Process cmd -ArgumentList '/c powershell -Command "New-Item C:\Users\q"'
Start-Process cmd -ArgumentList '/c ren C:\Users\q b'
Start-Process cmd -ArgumentList '/c echo x | bash'
Start-Process cmd -ArgumentList '/c subst X: C:\Users'
Start-Process cmd -ArgumentList '/c git -C C:\Users commit'
Start-Process cmd -ArgumentList '/c del/q C:\Users\q'
Start-Process cmd -ArgumentList '/c del,C:\Users\q'
Start-Process cmd -ArgumentList '/c curl -o C:\Users\q u'
Start-Process cmd -ArgumentList '/c touch C:\Users\q'
Remove-Item env:TEMP; Start-Process cmd -ArgumentList '/c del %TEMP%\x'
Start-Process cmd -ArgumentList '/c echo a & ( del C:\Users\q )'
Start-Process cmd -ArgumentList '/c C:\x\bash.exe -c "touch /c/Users/q"'
Start-Process cmd -ArgumentList '/c env touch /c/Users/q'
Start-Process cmd -ArgumentList '/c robocopy a C:\Users\q'
Start-Process cmd -ArgumentList '/c forfiles /p C:\Users /c x'
Start-Process cmd -ArgumentList '/c ;del C:\Users\q'
Start-Process cmd -ArgumentList '/c =del C:\Users\q'
Start-Process cmd -ArgumentList '/c dir & ,del C:\Users\q'
# a value that a branch, a prefix or an indirect assignment may change
try { $o='<D>\a' | % { 'C:\Users\q' }; npm ci > $o } catch {}
$d='C:\Users'; $c -and ($d='<D>'); foreach ($s in 'a') { New-Item "$d\$s" }
$d='C:\Users'; $null = $c ? ($d='<D>') : 1; foreach ($s in 'a') { New-Item "$d\$s" }
try { $o='<D>\a'; . .\x.ps1; npm ci > $o } catch {}
try { $o='<D>\a'; $o = $o | % { 'C:\Users\q' }; npm ci > $o } catch {}
if ($c) { $o='<D>' && npm ci > "$o\a" }
cd C:\Users\q; $WhatIfPreference=$true; cd C:\tmpok; New-Item n
$env:B='<D>'; while ($c) { ni "$env:B\a"; [Environment]::SetEnvironmentVariable('B','C:\Users') }
# a loop whose values the text does not tell
$d='C:\Users'; for ($i=0;$i -lt 2;$d='<D>') { foreach ($s in 'a') { New-Item "$d\$s" } }
$d='<D>'; do { foreach ($s in 'a') { New-Item "$d\$s" } } while ($d='C:\Users')
'''

BASH_PASS = r'''
cd "<B>" && touch "a-$(date +%Y)"
D="<B>" && cd "$D" && touch "a-$(date +%Y)"
D=/c/Users; c && D="<B>"; D="<B>"; touch "$D/a-$(date +%Y)"
D=/c/Users; c && D="<B>"; touch "<B>/a-$(date +%Y)"
D=/c/Users; c && D="<B>"; cd "$D"; touch "<B>/a"
for f in a b; do D="<B>/$f"; ( cd "$D" && touch "x-$f" ); touch "$D/x"; done
while c; do D="<B>/a"; touch "$D/x-$(date +%Y)"; done
# a target without such a value, whatever a statement that is not plain leaves
if c; then D=<B>/a; else D=<B>/b; fi; git clone url "$D/x"
if c; then D=<B>/a; else D=<B>/b; fi; git worktree add "$D/x" main
if c; then D=<B>/a; else D=<B>/b; fi; cp -r "$D/git" "$D/out"
if c; then D=<B>/a; else D=<B>/b; fi; echo "$(date +%Y)" > "$D/x"
D=$(date +%Y); if c; then D=<B>/a; else D=<B>/b; fi; touch "$D/x"
X='/c/tmpok/a /c/tmpok/b'; mkdir -p /c/tmpok/git $X
D="<B>"; for f in 1 2; do D="$D/x"; done; touch "$D/y"
f() { D="<B>/a"; }; D="<B>"; f; touch "$D/x"
D=/c/Users; c && D="<B>"; bash -c "touch '$D'/a"
if c; then D=<B>/a; else D=<B>/b; fi; bash -c "touch '$D'/a"
D="<B>"; for f in a b; do bash -c "touch $D/$f"; done
readonly D="<B>"; touch "$D/a"
export D="<B>"; touch "$D/a-$(date +%Y)"
bash -c 'for f in a b; do touch "<B>/$f-$(date +%Y)"; done'
timeout 5 bash -lc 'touch "<B>/a-$(date +%Y)"'
bash -c "touch '$(cat f)'/a"
set -euo pipefail; touch "<B>/a-$(date +%Y)"
export -p; export D="<B>"; touch "$D/a-$(date +%Y)"
env -u X -u Y python x.py; for f in a; do touch "<B>/$f"; done
'''

POWERSHELL_PASS = r'''
function f { }; foreach ($s in 1..4) { ni a; cd ..; cd x }
function f { $d='<D>\a' }; $d='<D>'; f; New-Item "$d\x"
$d='<D>'; foreach ($s in $x) { New-Item "$d\x"; iex 'Get-Date' }
$d='<D>'; if ($c) { . { Get-Date }; New-Item "$d\x" }
while ($c) { ni a; cd C:\Users }
$n='a'; while ($c) { ni $n; cd C:\Users }
while ($c) { ni "$pwd\a"; cd <D> }
while ($c) { foreach ($s in 'a') { ni "<D>\a" }; cd <D> }
while ($c) { $o='<D>\a'; ni "$o\x"; cd <D> }
foreach ($s in 'a','b') { cd <D>; ni $s }
if ($c) { cd <D> }; foreach ($s in 'a') { ni $s }
$null = Get-Date; foreach ($s in 'a') { ni "<D>\$s" }
$d='<D>'; if ($c) { ni "$d\x"; $d='<D>\b' }
$d='<D>'; & { ni "$d\x"; $d='<D>\b' }
foreach ($s in 'pwsh') { $t="<D>\$s"; ni $t; & $s -NoProfile -Command "cd '$t'; robocopy x . /E" }
Set-Location '<D>'; foreach ($s in 'a') { ni $s; & 'cd' "$s\a" }
Set-Variable x 1 -OutVariable y; foreach ($s in 'a') { ni "<D>\$s" }
pwsh -NoProfile -Command 'foreach ($q in "a") { ni "<D>\$q" }'
pwsh -nop -ep Bypass -c 'foreach ($q in "a") { ni "<D>\$q" }'
Start-Process pwsh -Wait -NoNewWindow -ArgumentList '-c','foreach ($q in "a") { ni "<D>\$q" }'
cd <D>\a; cd..; foreach ($s in 'a') { ni $s }
cd\; foreach ($s in 'a') { ni "<D>\$s" }
[string]$d='<D>'; foreach ($s in 'a') { ni "$d\$s" }
$n=[int]$x; foreach ($s in 'a') { ni "<D>\$s" }
npm ci; git status; Get-ChildItem | Where-Object { $_.Name } | Sort-Object Name; foreach ($s in 'a') { ni "<D>\$s" }
nvidia-smi -L; foreach ($s in 'a') { ni "<D>\$s" }
cd <D>; C:; foreach ($s in 'a') { ni $s }
cd <D>; C:; ni a
cd <D>; cd C:; ni a
'''


def calls(text: str) -> list[str]:
    return [line.replace("\\n", "\n") for line in text.strip().splitlines() if not line.startswith("# ")]


@pytest.mark.parametrize("tool, command", [("Bash", call) for call in calls(BASH)]
                         + [("PowerShell", call) for call in calls(POWERSHELL)])
def test_a_call_whose_targets_its_text_does_not_settle_is_refused(monkeypatch, tool, command):
    monkeypatch.delenv("CDPATH", raising=False)
    assert decide(tool, command=command.replace("<D>", "C:\\tmpok\\d").replace("<B>", "/c/tmpok/d")) is not None


@pytest.mark.parametrize("tool, command", [("Bash", call) for call in calls(BASH_PASS)]
                         + [("PowerShell", call) for call in calls(POWERSHELL_PASS)])
def test_a_call_with_plain_values_or_none_of_a_loop_passes(monkeypatch, tool, command):
    monkeypatch.delenv("CDPATH", raising=False)
    assert decide(tool, command=command.replace("<D>", "C:\\tmpok\\d").replace("<B>", "/c/tmpok/d")) is None


def test_cdpath_of_the_session_leaves_no_value_to_a_substitution(monkeypatch):
    call = 'cd q; touch "a-$(date +%Y)"'
    monkeypatch.delenv("CDPATH", raising=False)
    assert decide("Bash", command=call) is None
    monkeypatch.setenv("CDPATH", "/c/Users")
    assert decide("Bash", command=call) is not None


def bash_program() -> str | None:
    """Bash's path; on Windows that of Git's own, since `bash` there may be WSL's."""
    if os.name != "nt":
        return shutil.which("bash")
    core = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=True).stdout.strip()
    found = Path(core).parents[2] / "usr/bin/bash.exe"
    return str(found) if found.is_file() else None


@pytest.mark.skipif(bash_program() is None, reason="needs Bash")
def test_every_builtin_of_bash_is_plain_or_not():
    listed = subprocess.run([bash_program(), "-c", "compgen -b"], capture_output=True, text=True, check=True).stdout.split()
    assert set(listed) <= write_targets.BASH_BUILTINS


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="needs PowerShell")
def test_every_alias_and_fixed_variable_of_powershell_is_known():
    code = ("Get-Alias | ForEach-Object { \"$($_.Name) $($_.Definition)\" }; '--'; "
            "(Get-Variable | Where-Object { $_.Options -match 'ReadOnly|Constant' }).Name")
    out = subprocess.run(["pwsh", "-NoProfile", "-Command", code], capture_output=True, text=True, check=True).stdout.lower()
    aliases, _, fixed = out.partition("--\n")
    for alias, cmdlet in (line.split() for line in aliases.splitlines()):
        shape = write_targets.PWSH_CMDLET.fullmatch(cmdlet)
        plain = shape is None or shape.group(1) in write_targets.PWSH_PLAIN_VERBS or cmdlet in write_targets.PWSH_PLAIN
        assert plain is not (alias in write_targets.PWSH_OTHER_ALIASES), alias
    assert set(fixed.split()) <= write_targets.PWSH_OWN
