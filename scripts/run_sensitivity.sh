#!/bin/bash
# Sensitivity analysis: run experiments across a matrix of tc netem parameters.
# Each configuration runs N times.
#
# Usage: ./run_sensitivity.sh <N_per_config>
# Example: ./run_sensitivity.sh 3

set -e

N="${1:-3}"
CC="reno"
BASE_NAME="phase2_sensitivity"
HOST_BASE="$HOME/Documents/CCPM/shared/experiments"

# Parameter matrix: delay loss_rate
# Format: "delay_spec|loss_spec|label"
CONFIGS=(
    "15ms|loss 0%|d15_l0"
    "15ms 3ms distribution normal|loss 0.1% 25%|d15j3_l01"
    "15ms 3ms distribution normal|loss 0.5% 25%|d15j3_l05"
    "15ms 3ms distribution normal|loss 1.0% 25%|d15j3_l10"
    "30ms 5ms distribution normal|loss 0.1% 25%|d30j5_l01"
    "30ms 5ms distribution normal|loss 0.5% 25%|d30j5_l05"
    "50ms 10ms distribution normal|loss 0.1% 25%|d50j10_l01"
    "50ms 10ms distribution normal|loss 0.5% 25%|d50j10_l05"
)

IFACE="enp0s8"
IFB="ifb1"
QLOG_DIR="/tmp/qlogs"

echo "========================================="
echo " Sensitivity Analysis: ${#CONFIGS[@]} configs × $N runs"
echo "========================================="

for cfg in "${CONFIGS[@]}"; do
    IFS='|' read -r DELAY LOSS LABEL <<< "$cfg"
    EXPNAME="${BASE_NAME}_${LABEL}"
    EXPDIR="/mnt/shared/experiments/${EXPNAME}"
    HOST_EXPDIR="${HOST_BASE}/${EXPNAME}"
    mkdir -p "$HOST_EXPDIR"

    echo ""
    echo "=== Config: $LABEL (delay=$DELAY, $LOSS) ==="

    # Apply tc
    ssh -p 2203 router@localhost "
        sudo tc qdisc del dev $IFACE root 2>/dev/null || true
        sudo tc qdisc del dev $IFB root 2>/dev/null || true
        sudo tc qdisc del dev $IFACE ingress 2>/dev/null || true
        sudo modprobe ifb 2>/dev/null || true
        sudo ip link set $IFB up 2>/dev/null || true
        sudo tc qdisc add dev $IFACE handle ffff: ingress
        sudo tc filter add dev $IFACE parent ffff: protocol ip u32 match u32 0 0 action mirred egress redirect dev $IFB
        sudo tc qdisc add dev $IFACE root handle 1: htb default 10
        sudo tc class add dev $IFACE parent 1: classid 1:10 htb rate 50mbit
        sudo tc qdisc add dev $IFACE parent 1:10 handle 10: netem delay $DELAY $LOSS
        sudo tc qdisc add dev $IFB root handle 1: netem delay $DELAY $LOSS
    " 2>/dev/null

    # Save config
    cat > "$HOST_EXPDIR/config.json" <<EOF
{"label":"$LABEL","delay":"$DELAY","loss":"$LOSS","cc":"$CC","runs":$N}
EOF

    for i in $(seq 1 "$N"); do
        RUN=$(printf "run_%03d" "$i")
        RUNDIR="${EXPDIR}/${RUN}"
        HOST_RUNDIR="${HOST_EXPDIR}/${RUN}"
        mkdir -p "$HOST_RUNDIR"

        echo -n "  [$i/$N] "

        ssh -p 2204 server@localhost "rm -rf $QLOG_DIR && mkdir -p $QLOG_DIR"
        ssh -p 2203 router@localhost "nohup sudo capture.sh ${RUNDIR}/router_s8.pcap enp0s8 'udp port 4433' > /dev/null 2>&1 &"
        sleep 0.5

        ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null; sleep 0.3; \
            nohup env QLOGDIR=$QLOG_DIR SSLKEYLOGFILE=/mnt/shared/keylog/all_keys.log \
            ~/quiche/target/release/quiche-server \
            --listen 192.168.57.10:4433 --root ~/www/ \
            --cert ~/quiche/apps/src/bin/cert.pem --key ~/quiche/apps/src/bin/pkey.pem \
            --cc-algorithm $CC --no-retry > /tmp/quiche-server.log 2>&1 &"
        sleep 1.5

        if ! ssh -p 2204 server@localhost "ss -ulnp | grep -q 4433"; then
            echo "server fail, skip"
            ssh -p 2203 router@localhost "sudo pkill tcpdump 2>/dev/null" || true
            continue
        fi

        START=$(date +%s%N)
        ssh -p 2201 client1@localhost "mkdir -p ~/downloads && \
            ~/quiche-client --no-verify --dump-responses ~/downloads/ \
            --cc-algorithm $CC \
            https://192.168.57.10:4433/100MB.bin > /dev/null 2>&1"
        END=$(date +%s%N)
        DUR=$(( (END - START) / 1000000 ))

        ssh -p 2203 router@localhost "sudo pkill tcpdump 2>/dev/null" || true
        ssh -p 2204 server@localhost "pkill quiche-server 2>/dev/null" || true
        sleep 0.5
        ssh -p 2204 server@localhost "cp $QLOG_DIR/*.sqlog ${RUNDIR}/ 2>/dev/null" || true

        echo "done (${DUR}ms)"
        sleep 1
    done
done

echo ""
echo "========================================="
echo " Sensitivity analysis complete"
echo "========================================="
