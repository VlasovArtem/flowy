#!/bin/zsh
# fill.sh TEMPLATE OUT KEY=VALUE... : replace {{KEY}} with VALUE.
set -eu
tpl=$1 out=$2; shift 2
python3 -I - "$tpl" "$out" "$@" <<'EOF'
import sys
tpl, out, *kv = sys.argv[1:]
s = open(tpl).read()
for pair in kv:
    k, v = pair.split("=", 1)
    s = s.replace("{{" + k + "}}", v)
open(out, "w").write(s)
EOF
