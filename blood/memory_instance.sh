#!/bin/sh
# macOS Apple silicon. Start in an empty private prefix. No global instance is consulted.
set -eu
umask 077
if [ "$#" = 1 ]; then
  [ -x "$1" ]
  N=$(mktemp -d /private/tmp/cbnb.XXXXXXXX)
  mkdir "$N/home" "$N/tmp" "$N/project"
  cp "$1" "$N/nano-brain"
  cd "$N"
  printf '%s\n' "$N"
  exec /usr/bin/env -i HOME="$N/home" TMPDIR="$N/tmp" CLANG_MODULE_CACHE_PATH="$N/tmp/cache" PATH=/usr/bin:/bin:/usr/sbin:/sbin /bin/sh "$OLDPWD/blood/memory_instance.sh" run-isolated "$N"
fi
[ "$#" = 2 ] && [ "$1" = run-isolated ] && [ "$PWD" = "$2" ] || exit 2
case "$PWD" in /private/tmp/cbnb.????????) ;; *) exit 2 ;; esac
exec >build.log 2>&1
echo '40d2a06670a0382f5795949a8194882efaad753949eedf8870ef237cebc92cae  nano-brain' | shasum -a256 -c -
set -eu
P=$PWD
v=16.16
fetch() { /usr/bin/curl -q --proto '=https' -fLsS "$1" -o "$2"; }
fetch "https://ftp.postgresql.org/pub/source/v$v/postgresql-$v.tar.bz2.sha256" pg.sha256
fetch "https://ftp.postgresql.org/pub/source/v$v/postgresql-$v.tar.bz2" "postgresql-$v.tar.bz2"
echo '9d5cd8633043b75740d5d59749c6b7365e6aeb53c47098b1a5e80bb18f87881a  postgresql-16.16.tar.bz2' | shasum -a256 -c -
fetch "https://codeload.github.com/pgvector/pgvector/tar.gz/refs/tags/v0.8.1" vec.tgz
echo 'a9094dfb85ccdde3cbb295f1086d4c71a20db1d26bf1d6c39f07a7d164033eb4  vec.tgz' | shasum -a256 -c -
tar -xjf "postgresql-$v.tar.bz2"
tar -xzf vec.tgz
cd "postgresql-$v"
./configure --prefix="$P/pg" --without-icu --without-readline --without-zlib --disable-nls >"$P/configure.log"
make -s -j5
make -s install
for part in pg_trgm unaccent btree_gin; do
    make -s -C "contrib/$part" -j3 install
done
cd "$P/pgvector-0.8.1"
make -s -j3 PG_CONFIG="$P/pg/bin/pg_config" OPTFLAGS='' install
"$P/pg/bin/postgres" --version

cd "$P"
pg/bin/initdb -D db --no-locale -E UTF8 --auth-local=trust --auth-host=reject >init.log
stop_private() {
  if [ -n "${child:-}" ]; then kill -TERM "$child" 2>/dev/null || true; wait "$child" || true; fi
  "$P/pg/bin/pg_ctl" -D "$P/db" -m fast -w stop
}
trap 'exit 0' INT TERM HUP
trap stop_private EXIT
set -eu
P=$PWD
export HOME="$P/home" TMPDIR="$P/tmp" PATH="$P/pg/bin:/usr/bin:/bin:/usr/sbin:/sbin"
user=$(id -un)
port=$(python3 -IB -c 'import socket; s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
echo "$port" >port
echo "unix_socket_directories='$P'
listen_addresses=''
unix_socket_permissions=0700
shared_buffers='16MB'
max_connections=20
" >>db/postgresql.conf
pg_ctl -D "$P/db" -l "$P/db.log" -w start
psql -h "$P" -d postgres -X -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION vector; CREATE EXTENSION pg_trgm;'
cat > config.yml <<EOF
server:
  host: 127.0.0.1
  port: $port
database:
  url: "postgres://$user@localhost/postgres?host=$P&sslmode=disable"
embedding:
  provider: ollama
  url: http://127.0.0.1:$port/disabled
  model: disabled
EOF

mkdir -p "$HOME/.nano-brain"
cp config.yml "$HOME/.nano-brain/config.yml"
cd "$P/project"
/usr/bin/sandbox-exec -p "(version 1)(allow default)(deny file-read* (subpath \"/Users\"))(deny file-write*)(allow file-write* (subpath \"$P\") (literal \"/dev/null\"))(deny network*)(allow network-bind network-inbound (local ip \"localhost:$port\"))(allow network-outbound (remote unix-socket (subpath \"$P\")))(deny process-exec (subpath \"/Applications/Orca.app\"))" "$P/nano-brain" serve --serve-only >"$P/brain.log" 2>&1 &
child=$!
wait "$child"
child=

