#!/usr/bin/env bash
# Run from the repository root with a pinned SSH destination and a disposable VM.
set -euo pipefail
umask 077
test "$#" -gt 0 || { echo "Supply SSH options and a demo host" >&2; exit 2; }
database=${REHEARSAL_DATABASE:-sqlite}
case "$database" in
    sqlite|postgres) ;;
    *) echo "REHEARSAL_DATABASE must be sqlite or postgres" >&2; exit 2 ;;
esac
vm=(ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes "$@")
fixture=backend/tests/provider_rehearsal
work=$(mktemp -d)
remote=""
containers=()
cleanup() {
    set +e
    if [[ -n ${tunnel:-} ]]; then kill "$tunnel" 2>/dev/null; wait "$tunnel" 2>/dev/null; fi
    for id in "${containers[@]}"; do docker stop -t 2 "$id" >/dev/null; done
    if [[ "$remote" =~ ^/tmp/vg-rehearsal\.[a-zA-Z0-9]{8}$ ]]; then
        "${vm[@]}" "cd '$remote' && for file in server1.pid server2.pid; do
            test -s \$file || continue
            pid=\$(cat \$file)
            if test \"\$(readlink /proc/\$pid/cwd)\" = '$remote'; then kill -TERM \"\$pid\"; fi
        done" </dev/null
        "${vm[@]}" "rm -rf -- '$remote'" </dev/null
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
remote=$("${vm[@]}" 'mktemp -d /tmp/vg-rehearsal.XXXXXXXX' </dev/null)
[[ "$remote" =~ ^/tmp/vg-rehearsal\.[a-zA-Z0-9]{8}$ ]]
echo "Preparing disposable provider and VM directory"
script=$(realpath "$fixture/prepare.py")
(
    cd "$work"
    python3 "$script"
    openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
        -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" -keyout key.pem -out cert.pem 2>/dev/null
)
pin=$(openssl x509 -in "$work/cert.pem" -pubkey -noout | openssl pkey -pubin -outform der | openssl dgst -sha256 -binary | openssl base64 -A)
tar -C "$work" -cf - key.pem cert.pem client.json | "${vm[@]}" "cd '$remote' && umask 077 && tar xf -"
# The private parent directory remains mode 0700. Only these individual files are mounted.
chmod 644 "$work"/{key.pem,cert.pem,rehearsal-realm.json}
for port in 18446 18447; do
    containers+=("$(docker run --rm -d -p "127.0.0.1:$port:8443" \
        -v "$work/key.pem:/tmp/key.pem:ro" -v "$work/cert.pem:/tmp/cert.pem:ro" \
        -v "$work/rehearsal-realm.json:/opt/keycloak/data/import/rehearsal-realm.json:ro" \
        quay.io/keycloak/keycloak:26.8.3@sha256:d4b6ba7b426d96b94d4b47d631d6eaa435c86a4857785491522aec92c51bc222 \
        start-dev --import-realm --http-enabled=false --hostname=https://localhost:18443 \
        --https-certificate-file=/tmp/cert.pem --https-certificate-key-file=/tmp/key.pem)")
done
mkdir "$work/issuer"
chmod 755 "$work/issuer"
proxy=""
certs=/realms/rehearsal/protocol/openid-connect/certs
select_signer() {
    echo "proxy_pass https://127.0.0.1:$1;" >"$work/issuer/upstream.conf"
    chmod 644 "$work/issuer/upstream.conf"
    if [[ -n ${proxy:-} ]]; then
        docker exec "$proxy" nginx -s reload
        for i in {1..30}; do
            if curl -fs --max-time 3 --cacert "$work/cert.pem" "https://localhost:18443$certs" |
                python3 -c 'import json, sys
def signing_keys(data):
    return {(k["kid"], k["n"]) for k in data["keys"] if k.get("use") == "sig" and k.get("alg") == "RS256"}
expected = signing_keys(json.load(open(sys.argv[1])))
sys.exit(0 if expected and signing_keys(json.load(sys.stdin)) == expected else 1)' "$work/$1.json"; then
                return 0
            fi
            sleep 0.2
        done
        return 1
    fi
}
select_signer 18446
proxy=$(docker run --rm -d --network host \
    -v "$(realpath "$fixture/nginx.conf"):/etc/nginx/nginx.conf:ro" \
    -v "$work/key.pem:/tmp/key.pem:ro" -v "$work/cert.pem:/tmp/cert.pem:ro" \
    -v "$work/issuer:/tmp/issuer:ro" \
    nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce)
containers+=("$proxy")
containers+=("$(docker run --rm -d -p 127.0.0.1:16379:6379 redis:7-alpine redis-server --save "" --appendonly no)")
containers+=("$(docker run --rm -d -p 127.0.0.1:13101:3000 "${DASHBOARD_IMAGE:?Set DASHBOARD_IMAGE to a local dashboard build}")")
db_forward=()
db_env="VERITYGRID_DATABASE_URL=sqlite:///rehearsal.db"
if [[ "$database" == postgres ]]; then
    # Keep both passwords out of SSH commands, URLs and the browser driver.
    password=$(openssl rand -hex 32)
    printf '127.0.0.1:15432:veritygrid:veritygrid:%s\n' "$password" >"$work/pgpass"
    printf 'POSTGRES_PASSWORD=%s\nVG_DB_PASSWORD=%s\n' "$(openssl rand -hex 32)" "$password" >"$work/pg.env"
    unset password
    pg=$(docker run --rm -d -p 127.0.0.1:15432:5432 --tmpfs /var/lib/postgresql/data \
        -e POSTGRES_DB=veritygrid --env-file "$work/pg.env" \
        -v "$(realpath deploy/postgres-init.sql):/docker-entrypoint-initdb.d/01-role.sql:ro" postgres:17-alpine)
    containers+=("$pg")
    for i in {1..45}; do
        if docker exec "$pg" pg_isready -q -h 127.0.0.1 -U veritygrid -d veritygrid; then break; fi
        sleep 1
    done
    docker exec "$pg" pg_isready -h 127.0.0.1 -U veritygrid -d veritygrid
    "${vm[@]}" "cd '$remote' && umask 077 && cat >pgpass" <"$work/pgpass"
    db_forward=(-R 127.0.0.1:15432:127.0.0.1:15432)
    db_env="VERITYGRID_DATABASE_URL=postgresql+psycopg://veritygrid@127.0.0.1:15432/veritygrid PGPASSFILE=$remote/pgpass"
fi
git ls-files -z -- backend/app backend/migrations backend/alembic.ini backend/pyproject.toml >"$work/inputs"
tar -cf - --null -T "$work/inputs" backend/tests/provider_rehearsal/serve.py |
    "${vm[@]}" "cd '$remote' && tar xf - --strip-components=1 && python3 -m venv venv && venv/bin/pip install --disable-pip-version-check -q '.[oidc]'"
for port in 18446 18447; do
    curl --retry 40 --retry-all-errors --retry-delay 1 --max-time 4 -fs --cacert "$work/cert.pem" \
        "https://localhost:$port$certs" -o "$work/$port.json"
done
python3 "$fixture/pins.py" "$work"
tar -C "$work" -cf - overlap.json retired.json | "${vm[@]}" "cd '$remote' && umask 077 && tar xf -"
env_cmd="cd '$remote' && export $db_env PYTHONPATH=. &&"
ssh -n -o LogLevel=ERROR -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes \
    "${db_forward[@]}" \
    -L 127.0.0.1:18445:127.0.0.1:18445 -R 127.0.0.1:18443:127.0.0.1:18443 \
    -L 127.0.0.1:18448:127.0.0.1:18448 \
    -R 127.0.0.1:18444:127.0.0.1:18444 \
    -R 127.0.0.1:16379:127.0.0.1:16379 -R 127.0.0.1:13101:127.0.0.1:13101 "$@" \
    "$env_cmd umask 077 && venv/bin/alembic upgrade head && venv/bin/python tests/provider_rehearsal/serve.py --seed &&
        exec timeout 300 bash -c '
            venv/bin/python tests/provider_rehearsal/serve.py 1 >access1.log 2>server1.log &
            venv/bin/python tests/provider_rehearsal/serve.py 2 >access2.log 2>server2.log &
            wait -n'" &
tunnel=$!
ready() {
    curl -fs --max-time 3 --cacert "$work/cert.pem" -H "Host: 127.0.0.1:18444" "https://127.0.0.1:$1/auth/session" >/dev/null
}
for i in {1..60}; do
    if ready 18445 && ready 18448; then break; fi
    if ! kill -0 "$tunnel" 2>/dev/null; then
        "${vm[@]}" "cd '$remote' && grep -Eo '^[[:alnum:].]+(Error|Exception):' server*.log | tail -3" </dev/null
        exit 1
    fi
    sleep 1
done
ready 18445
ready 18448
echo "Both isolated HTTPS gateways ready ($database)"
preflight() {
    local strict=""
    if [[ ${2:-} == exact ]]; then strict=--require-exact-pins; fi
    "${vm[@]}" "$env_cmd venv/bin/python -m app.oidc_preflight '$1.json' --check-provider $strict --check-dashboard --ca-file cert.pem" </dev/null
}
preflight overlap
curl -fs --retry 10 --retry-connrefused --retry-delay 1 --cacert "$work/cert.pem" https://127.0.0.1:18444/auth/session >/dev/null
status=$(curl -sS --cacert "$work/cert.pem" -o /dev/null -w '%{http_code}' \
    -H "Host: unexpected.invalid" -H "X-Forwarded-Host: 127.0.0.1:18444" \
    "https://127.0.0.1:18444/auth/callback?code=log-canary-host")
[[ "$status" == 421 ]]
echo "Unexpected dashboard authority rejected at the proxy"
# One real peer, sixteen different spoofed identities. Leave Chrome's bucket untouched.
for i in {1..16}; do
    status=$(curl -sS --interface 127.0.0.2 --cacert "$work/cert.pem" -o /dev/null -w '%{http_code}' \
        -H "X-Forwarded-For: 192.0.2.$i" -H "X-Forwarded-Proto: http" \
        "https://127.0.0.1:18444/auth/callback?code=log-canary-$i&replica=$((1 + i % 2))")
    if (( i <= 15 )); then [[ "$status" == 400 ]]; else [[ "$status" == 429 ]]; fi
done
echo "Shared proxy quota enforced across both replicas"
coproc DRIVER { "${BROWSER_PYTHON:-python3}" -u "$fixture/browser.py" "$pin"; }
driver=$DRIVER_PID
input=${DRIVER[1]}
output=${DRIVER[0]}
expect_phase() {
    local marker
    if ! read -r -t 100 marker <&"$output" || [[ "${marker%$'\r'}" != "$1" ]]; then
        echo "Browser did not reach $1" >&2
        return 1
    fi
}
cat "$work/password" >&"$input"
expect_phase REVIEW_OPEN
"${vm[@]}" "$env_cmd venv/bin/python tests/provider_rehearsal/serve.py --age-request" </dev/null
echo REQUEST_EXPIRED >&"$input"
expect_phase EXPIRY_DENIED
"${vm[@]}" "$env_cmd venv/bin/python tests/provider_rehearsal/serve.py --cleanup-reviewers" </dev/null
echo RESTAGED >&"$input"
expect_phase GRANTED
"${vm[@]}" "$env_cmd venv/bin/python tests/provider_rehearsal/serve.py --grant-id" </dev/null >&"$input"
expect_phase READY
recover_and_verify() {
    local scope=$1 confirmation=$2 result receipt
    result=$("${vm[@]}" "$env_cmd venv/bin/python -m app.session_recovery $scope --confirm-revoke $confirmation" </dev/null)
    receipt=${result##*Recovery ID = }
    [[ "$receipt" =~ ^[0-9a-f-]{36}$ ]] || return 1
    "${vm[@]}" "$env_cmd venv/bin/python -m app.session_recovery $scope --verify-recovery $receipt" </dev/null
}
recover_and_verify "--organization alpha" org/alpha
echo RECOVERED >&"$input"
expect_phase AGE
"${vm[@]}" "$env_cmd venv/bin/python tests/provider_rehearsal/serve.py --age-sessions" </dev/null
echo AGED >&"$input"
expect_phase SWITCH
select_signer 18447
preflight overlap
if preflight overlap exact >"$work/overlap.log" 2>&1; then
    echo "Exact pin check unexpectedly accepted the overlap configuration" >&2
    exit 1
fi
grep -Fq 'OIDC provider check failed. Unadvertised pins = 1.' "$work/overlap.log"
echo STANDBY >&"$input"
expect_phase RETIRE
for replica in 1 2; do
    "${vm[@]}" "cd '$remote' && pid=\$(cat server$replica.pid) && test \"\$(readlink /proc/\$pid/cwd)\" = '$remote' && kill -USR1 \"\$pid\" && timeout 5 sh -c 'until test -f retired$replica.ready; do sleep 0.1; done'" </dev/null
done
select_signer 18446
if preflight retired exact >"$work/denied.log" 2>&1; then
    echo "Retired signer unexpectedly accepted" >&2
    exit 1
fi
grep -q "Unapproved provider signing key" "$work/denied.log"
echo "Retired signer rejected by preflight"
echo ORIGINAL >&"$input"
expect_phase RESTORE
select_signer 18447
preflight retired exact
echo STANDBY >&"$input"
expect_phase RESET_ALL
recover_and_verify --all-organizations all-organizations
"${vm[@]}" "$env_cmd venv/bin/python tests/provider_rehearsal/serve.py --verify" </dev/null
echo RECOVERED >&"$input"
expect_phase PASSED
wait "$driver"
"${vm[@]}" "cd '$remote' &&
    grep -q 'POST /auth/login HTTP/.*303' access1.log &&
    grep -q 'GET /auth/callback HTTP/.*303' access2.log &&
    grep -q '127.0.0.2.*GET /auth/callback HTTP/.*400' access2.log &&
    grep -q '127.0.0.2.*GET /auth/callback HTTP/.*429' access1.log &&
    ! grep -Eq 'code=|state=|nonce=|session_state=|log-canary' access*.log server*.log" </dev/null
docker logs "$proxy" >"$work/proxy.log" 2>&1
grep -Fq '127.0.0.2 GET /auth/callback 429 127.0.0.1:18445' "$work/proxy.log"
grep -Fq 'POST /auth/login 303 127.0.0.1:18445' "$work/proxy.log"
grep -Fq 'GET /auth/callback 303 127.0.0.1:18448' "$work/proxy.log"
[[ $(grep -Fc 'POST /auth/logout 204 127.0.0.1:18445' "$work/proxy.log") -eq 2 ]]
# Five expiry or revocation checks and two explicit logouts reach both replicas.
for port in 18445 18448; do
    [[ $(grep -Fc "GET /auth/session 200 127.0.0.1:$port" "$work/proxy.log") -ge 7 ]]
done
if grep -Eq 'log-canary|code=|state=|nonce=|session_state=' "$work/proxy.log"; then exit 1; fi
if grep -Fq -f "$work/password" "$work/proxy.log"; then exit 1; fi
if [[ "$database" == postgres ]]; then
    cut -d: -f5 "$work/pgpass" >"$work/db-marker"
    if grep -Fq -f "$work/db-marker" "$work/proxy.log"; then exit 1; fi
fi
echo "PASS - reviewer disablement, Nginx, signing key rollover, idle and absolute expiry, Keycloak, scoped and global recovery, role denial, logout, audit chains and query suppression"
