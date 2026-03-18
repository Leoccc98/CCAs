#!/bin/bash
# CCPM Experiment Runner
# Usage: ./run_experiment.sh <experiment_name> [cc_algorithm]
# Example: ./run_experiment.sh baseline cubic
#          ./run_experiment.sh test1 reno

set -e

NAME="${1:?Usage: $0 <experiment_name> [cc_algorithm]}"
CC="${2:-cubic}"
EXPDIR="/mnt/shared/experiments/${NAME}"
HOST_EXPDIR="$HOME/Documents/CCPM/shared/experiments/${NAME}"

echo "========================================="
echo " Experiment: $NAME"
echo " CC Algorithm: $CC"
echo " Output: $HOST_EXPDIR"
echo "========================================="

# --- 0. Create experiment directory ---
mkdir -p "$HOST_EXPDIR"

# --- 1. Start captures on all 4 points ---
echo "[1/5] Starting captures..."

ssh -p 2201 client1@localhost "nohup sudo capture.sh ${EXPDIR}/client1.pcap enp0s3 'udp port 4433' > /dev/null 2>&1 &"
ssh -p 2203 router@localhost "nohup sudo capture.sh ${EXPDIR}/router_s3.pcap enp0s3 'udp port 4433' > /dev/null 2>&1 &"
ssh -p 2203 router@localhost "nohup sudo capture.sh ${EXPDIR}/router_s8.pcap enp0s8 'udp port 4433' > /dev/null 2>&1 &"
ssh -p 2204 server@localhost "nohup sudo capture.sh ${EXPDIR}/server.pcap enp0s3 'udp port 4433' > /dev/null 2>&1 &"

sleep 2
echo "  4 capture points active"

# --- 2. Start server ---
echo "[2/5] Starting quiche-server (cc=$CC)..."

ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null; sleep 1; \
    nohup env SSLKEYLOGFILE=/mnt/shared/keylog/all_keys.log \
    ~/quiche/target/release/quiche-server \
    --listen 192.168.57.10:4433 \
    --root ~/www/ \
    --cert ~/quiche/apps/src/bin/cert.pem \
    --key ~/quiche/apps/src/bin/pkey.pem \
    --cc-algorithm $CC \
    --no-retry \
    > /tmp/quiche-server.log 2>&1 &"

sleep 2
LISTENING=$(ssh -p 2204 server@localhost "ss -ulnp | grep 4433")
if [ -z "$LISTENING" ]; then
    echo "  ERROR: server not listening!"
    exit 1
fi
echo "  Server listening on 4433"

# --- 3. Client download ---
echo "[3/5] Client1 downloading 100MB..."

ssh -p 2201 client1@localhost "mkdir -p ~/downloads && \
    ~/quiche-client --no-verify \
    --dump-responses ~/downloads/ \
    --cc-algorithm $CC \
    https://192.168.57.10:4433/100MB.bin > /dev/null 2>&1"

echo "  Download complete"

# --- 4. Stop everything ---
echo "[4/5] Stopping captures and server..."

ssh -p 2201 client1@localhost "sudo pkill tcpdump 2>/dev/null" || true
ssh -p 2203 router@localhost "sudo pkill tcpdump 2>/dev/null" || true
ssh -p 2204 server@localhost "sudo pkill tcpdump 2>/dev/null; pkill quiche-server 2>/dev/null" || true

sleep 1

# Save experiment metadata
cat > "$HOST_EXPDIR/info.txt" <<EOF
Experiment: $NAME
CC Algorithm: $CC
Date: $(date '+%Y-%m-%d %H:%M:%S')
EOF

# --- 5. Summary ---
echo "[5/5] Results:"
echo ""
ls -lh "$HOST_EXPDIR"/
echo ""
echo "========================================="
echo " Experiment '$NAME' complete"
echo " Directory: $HOST_EXPDIR"
echo " TLS keys:  ~/Documents/CCPM/shared/keylog/all_keys.log"
echo "========================================="
