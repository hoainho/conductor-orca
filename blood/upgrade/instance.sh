#!/bin/sh
# Fresh synthetic instance. Reuse only binaries from the separate pinned build.
set -eu
umask 077
if [ "$#" = 2 ]; then
    base=$1
    case "$base" in /private/tmp/cbnb.????????) ;; *) exit 2;; esac
    [ -x "$base/pg/bin/postgres" ] && [ -x "$2" ] || exit 2
    echo "f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d  $base/pg/bin/postgres" | shasum -a256 -c - >&2
    echo "95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7  $base/pg/bin/psql" | shasum -a256 -c - >&2
    n=$(mktemp -d /private/tmp/cbnb.XXXXXXXX)
    echo "$n"
    mkdir "$n/home" "$n/tmp" "$n/project" "$n/libexec"
    cp "$2" "$n/libexec/conductor-memory"
    cp "$base/nano-brain" "$n/nano-brain"
    echo "40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae  $n/nano-brain" | shasum -a256 -c - >&2
    exec /usr/bin/env -i HOME="$n/home" TMPDIR="$n/tmp" PATH="$base/pg/bin:/usr/bin:/bin:/usr/sbin:/sbin" /bin/sh "$0" run "$n" "$base"
fi
[ "$1" = run ] && [ "$HOME" = "$2/home" ]
P=$2
cd "$P"
exec >start.log 2>&1
initdb -D db --no-locale -E UTF8 --auth-local=trust --auth-host=reject >init.log
echo "unix_socket_directories='$P'
listen_addresses=''
unix_socket_permissions=0700
shared_buffers='16MB'
max_connections=20" >>db/postgresql.conf
pg_ctl -D db -l db.log -w start
stop() {
    for pid in "$brain" "$provider"; do
        [ -z "$pid" ] || kill -TERM "$pid" 2>/dev/null || true
        [ -z "$pid" ] || wait "$pid" || true
    done
    pg_ctl -D "$P/db" -m fast -w stop
}
brain= provider=
trap stop EXIT
trap 'exit 0' HUP INT TERM
psql -h "$P" -X -d postgres -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION vector; CREATE EXTENSION pg_trgm;'
set -- $(python3 -IBS -c 'import socket
a,b=socket.socket(),socket.socket()
for s in (a,b):
 s.bind(("127.0.0.1",0))
 print(s.getsockname()[1])')
port=$1
local=$2
echo "$port" >port
echo "$local" >provider.port
mkdir -m700 "$HOME/.nano-brain"
cat >"$HOME/.nano-brain/config.yml" <<EOF
server:
  host: 127.0.0.1
  port: $port
database:
  url: "postgres://$(id -un)@localhost/postgres?host=$P&sslmode=disable"
embedding:
  provider: ollama
  url: http://127.0.0.1:$local
  model: apple-en-512-r1
EOF
cd "$P/project"
common="(version 1)(allow default)(deny file-read* (subpath \"/Users\") (subpath \"/private/tmp\"))(allow file-read* (subpath \"$P\"))(deny file-write*)(allow file-write* (subpath \"$P\") (literal \"/dev/null\"))(deny network*)(deny process-exec (subpath \"/Applications/Orca.app\"))"
/usr/bin/sandbox-exec -p "$common(allow network-bind network-inbound (local ip \"localhost:$local\"))" "$P/libexec/conductor-memory" serve-embeddings "$local" >"$P/provider.log" 2>&1 &
provider=$!
echo "$provider" >"$P/provider.pid"
/usr/bin/sandbox-exec -p "$common(allow network-bind network-inbound (local ip \"localhost:$port\"))(allow network-outbound (remote ip \"localhost:$local\") (remote unix-socket (subpath \"$P\")))" "$P/nano-brain" serve >"$P/brain.log" 2>&1 &
brain=$!
echo "$brain" >"$P/brain.pid"
wait "$brain"
