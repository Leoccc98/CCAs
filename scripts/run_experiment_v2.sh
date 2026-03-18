#!/bin/bash
# CCPM Experiment Runner v2 — with qlog, randomized tc, and multi-run support
#
# Usage: ./run_experiment_v2.sh <experiment_name> [options]
#
# Options:
#   --cc <algo>         Congestion control algorithm (default: reno)
#   --tc-profile <p>    TC netem profile: deterministic|mild|moderate|harsh (default: moderate)
#   --runs <N>          Number of runs (default: 1)
#   --file <name>       File to download (default: 100MB.bin)
#   --qlog-dir <dir>    Server qlog directory (default: /tmp/qlogs)
#
# Example:
#   ./run_experiment_v2.sh phase1_reno --cc reno --tc-profile moderate --runs 5

set -e

# Parse arguments
NAME="${1:?Usage: $0 <experiment_name> [--cc algo] [--tc-profile p] [--runs N] [--file name]}"
shift

CC="reno"
TC_PROFILE="moderate"
RUNS=1
DL_FILE="100MB.bin"
QLOG_DIR="/tmp/qlogs"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --cc) CC="$2"; shift 2 ;;
        --tc-profile) TC_PROFILE="$2"; shift 2 ;;
        --runs) RUNS="$2"; shift 2 ;;
        --file) DL_FILE="$2"; shift 2 ;;
        --qlog-dir) QLOG_DIR="$2"; shift 2 ;;
        *) echo "Unknown option: $1"; exit 1 ;;
    esac
done

BASE_EXPDIR="/mnt/shared/experiments/${NAME}"
HOST_BASE="$HOME/Documents/CCPM/shared/experiments/${NAME}"

echo "========================================="
echo " Experiment: $NAME"
echo " CC: $CC | TC: $TC_PROFILE | Runs: $RUNS"
echo " File: $DL_FILE"
echo " Output: $HOST_BASE"
echo "========================================="

mkdir -p "$HOST_BASE"

# Save experiment metadata
cat > "$HOST_BASE/config.json" <<EOF
{
    "name": "$NAME",
    "cc_algorithm": "$CC",
    "tc_profile": "$TC_PROFILE",
    "runs": $RUNS,
    "download_file": "$DL_FILE",
    "date": "$(date -Iseconds)"
}
EOF

for RUN in $(seq 1 "$RUNS"); do
    EXPDIR="${BASE_EXPDIR}/run_$(printf '%03d' $RUN)"
    HOST_EXPDIR="${HOST_BASE}/run_$(printf '%03d' $RUN)"
    mkdir -p "$HOST_EXPDIR"

    echo ""
    echo "--- Run $RUN/$RUNS ---"

    # 0. Apply TC rules with randomness
    echo "[0] Applying TC profile: $TC_PROFILE"
    ssh -p 2203 router@localhost "sudo /usr/local/bin/setup-tc-random.sh $TC_PROFILE" 2>/dev/null || \
        echo "  WARNING: TC script not deployed on router. Using existing rules."

    # 1. Clean server qlog dir
    ssh -p 2204 server@localhost "rm -rf $QLOG_DIR && mkdir -p $QLOG_DIR"

    # 2. Start captures on router (both interfaces)
    echo "[1] Starting captures..."
    ssh -p 2203 router@localhost "nohup sudo capture.sh ${EXPDIR}/router_s3.pcap enp0s3 'udp port 4433' > /dev/null 2>&1 &"
    ssh -p 2203 router@localhost "nohup sudo capture.sh ${EXPDIR}/router_s8.pcap enp0s8 'udp port 4433' > /dev/null 2>&1 &"
    sleep 1

    # 3. Start server with qlog enabled
    echo "[2] Starting quiche-server (cc=$CC, qlog=$QLOG_DIR)..."
    ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null; sleep 0.5; \
        nohup env QLOGDIR=$QLOG_DIR SSLKEYLOGFILE=/mnt/shared/keylog/all_keys.log \
        ~/quiche/target/release/quiche-server \
        --listen 192.168.57.10:4433 \
        --root ~/www/ \
        --cert ~/quiche/apps/src/bin/cert.pem \
        --key ~/quiche/apps/src/bin/pkey.pem \
        --cc-algorithm $CC \
        --no-retry \
        > /tmp/quiche-server.log 2>&1 &"

    sleep 2
    LISTENING=$(ssh -p 2204 server@localhost "ss -ulnp | grep 4433" || true)
    if [ -z "$LISTENING" ]; then
        echo "  ERROR: server not listening!"
        continue
    fi

    # 4. Client download
    echo "[3] Client downloading $DL_FILE..."
    START_TIME=$(date +%s%N)

    ssh -p 2201 client1@localhost "mkdir -p ~/downloads && \
        ~/quiche-client --no-verify \
        --dump-responses ~/downloads/ \
        --cc-algorithm $CC \
        https://192.168.57.10:4433/$DL_FILE > /dev/null 2>&1"

    END_TIME=$(date +%s%N)
    DURATION_MS=$(( (END_TIME - START_TIME) / 1000000 ))
    echo "  Download complete (${DURATION_MS}ms)"

    # 5. Stop captures and server
    echo "[4] Stopping..."
    ssh -p 2203 router@localhost "sudo pkill tcpdump 2>/dev/null" || true
    ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null" || true
    sleep 1

    # 6. Copy qlog from server
    echo "[5] Collecting qlog..."
    ssh -p 2204 server@localhost "cp $QLOG_DIR/*.qlog ${EXPDIR}/ 2>/dev/null || \
        cp $QLOG_DIR/*.sqlog ${EXPDIR}/ 2>/dev/null || \
        echo 'WARNING: No qlog files found'"

    # Save run metadata
    cat > "$HOST_EXPDIR/run_info.json" <<RUNEOF
{
    "run": $RUN,
    "duration_ms": $DURATION_MS,
    "timestamp": "$(date -Iseconds)"
}
RUNEOF

    echo "  Files:"
    ls -lh "$HOST_EXPDIR"/ 2>/dev/null || echo "  (check /mnt/shared for files)"

    # Brief pause between runs to let state settle
    if [ "$RUN" -lt "$RUNS" ]; then
        sleep 2
    fi
done

echo ""
echo "========================================="
echo " Experiment '$NAME' complete ($RUNS runs)"
echo " Directory: $HOST_BASE"
echo "========================================="
