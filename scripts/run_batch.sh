#!/bin/bash
# Run N experiments sequentially with synchronized pcap + qlog capture.
# Lighter than run_experiment_v2.sh — no tc re-apply between runs, minimal overhead.
#
# Usage: ./run_batch.sh <experiment_name> <N> [--cc algo] [--file name]
# Example: ./run_batch.sh phase2_mild_30 30 --cc reno

set -e

NAME="${1:?Usage: $0 <name> <N> [--cc algo] [--file name]}"
N="${2:?Usage: $0 <name> <N>}"
shift 2

CC="reno"
DL_FILE="100MB.bin"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --cc) CC="$2"; shift 2 ;;
        --file) DL_FILE="$2"; shift 2 ;;
        *) echo "Unknown: $1"; exit 1 ;;
    esac
done

BASE="/mnt/shared/experiments/${NAME}"
HOST_BASE="$HOME/Documents/CCPM/shared/experiments/${NAME}"
QLOG_DIR="/tmp/qlogs"

mkdir -p "$HOST_BASE"

echo "========================================="
echo " Batch: $NAME ($N runs, cc=$CC)"
echo "========================================="

# Save config
cat > "$HOST_BASE/config.json" <<EOF
{
    "name": "$NAME",
    "cc_algorithm": "$CC",
    "runs": $N,
    "download_file": "$DL_FILE",
    "date": "$(date -Iseconds)"
}
EOF

for i in $(seq 1 "$N"); do
    RUN=$(printf "run_%03d" "$i")
    RUNDIR="${BASE}/${RUN}"
    HOST_RUNDIR="${HOST_BASE}/${RUN}"
    mkdir -p "$HOST_RUNDIR"

    echo ""
    echo "--- [$i/$N] $RUN ---"

    # Clean qlog
    ssh -p 2204 server@localhost "rm -rf $QLOG_DIR && mkdir -p $QLOG_DIR"

    # Start router captures
    ssh -p 2203 router@localhost "nohup sudo capture.sh ${RUNDIR}/router_s8.pcap enp0s8 'udp port 4433' > /dev/null 2>&1 &"
    sleep 0.5

    # Start server
    ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null; sleep 0.3; \
        nohup env QLOGDIR=$QLOG_DIR SSLKEYLOGFILE=/mnt/shared/keylog/all_keys.log \
        ~/quiche/target/release/quiche-server \
        --listen 192.168.57.10:4433 --root ~/www/ \
        --cert ~/quiche/apps/src/bin/cert.pem --key ~/quiche/apps/src/bin/pkey.pem \
        --cc-algorithm $CC --no-retry > /tmp/quiche-server.log 2>&1 &"
    sleep 1.5

    # Verify
    if ! ssh -p 2204 server@localhost "ss -ulnp | grep -q 4433"; then
        echo "  ERROR: server not listening, skipping"
        ssh -p 2203 router@localhost "sudo pkill tcpdump 2>/dev/null" || true
        continue
    fi

    # Download
    START=$(date +%s%N)
    ssh -p 2201 client1@localhost "mkdir -p ~/downloads && \
        ~/quiche-client --no-verify --dump-responses ~/downloads/ \
        --cc-algorithm $CC \
        https://192.168.57.10:4433/$DL_FILE > /dev/null 2>&1"
    END=$(date +%s%N)
    DUR=$(( (END - START) / 1000000 ))

    # Stop
    ssh -p 2203 router@localhost "sudo pkill tcpdump 2>/dev/null" || true
    ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null" || true
    sleep 0.5

    # Collect qlog
    ssh -p 2204 server@localhost "cp $QLOG_DIR/*.sqlog ${RUNDIR}/ 2>/dev/null" || true

    echo "  done (${DUR}ms)"

    # Brief settle
    sleep 1
done

echo ""
echo "========================================="
echo " Batch '$NAME' complete ($N runs)"
echo " Directory: $HOST_BASE"
echo "========================================="
