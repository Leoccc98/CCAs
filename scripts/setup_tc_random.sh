#!/bin/bash
# TC Netem configuration with controlled randomness
# Deploy to router VM at /usr/local/bin/setup-tc-random.sh
# Usage: setup_tc_random.sh [profile]
#   Profiles: deterministic, mild, moderate, harsh, custom
#
# This replaces the fixed-delay tc setup with randomized parameters
# to produce realistic, non-deterministic experiment results.

set -e

PROFILE="${1:-moderate}"
IFACE="enp0s8"         # Server-side interface: both directions shaped here
IFB="ifb1"

# Clean existing rules
tc qdisc del dev "$IFACE" root 2>/dev/null || true
tc qdisc del dev "$IFB" root 2>/dev/null || true
tc qdisc del dev "$IFACE" ingress 2>/dev/null || true

# Ensure IFB is up
modprobe ifb 2>/dev/null || true
ip link set "$IFB" up 2>/dev/null || true

# Redirect enp0s8 ingress (S→C data from server) to IFB for shaping
tc qdisc add dev "$IFACE" handle ffff: ingress
tc filter add dev "$IFACE" parent ffff: protocol ip u32 match u32 0 0 action mirred egress redirect dev "$IFB"

case "$PROFILE" in
    deterministic)
        # No randomness — for debugging only
        DELAY="15ms"
        JITTER=""
        LOSS=""
        RATE="50mbit"
        ;;
    mild)
        # Light jitter, very low loss
        DELAY="15ms 3ms distribution normal"
        LOSS="loss 0.1% 25%"
        RATE="50mbit"
        ;;
    moderate)
        # Moderate jitter and loss — default for experiments
        DELAY="25ms 5ms distribution normal"
        LOSS="loss 0.5% 25%"
        RATE="50mbit"
        ;;
    harsh)
        # High jitter, noticeable loss, reordering
        DELAY="50ms 15ms distribution normal"
        LOSS="loss 1.5% 25% reorder 5% 50%"
        RATE="20mbit"
        ;;
    custom)
        # Read from environment variables
        DELAY="${TC_DELAY:-25ms 5ms distribution normal}"
        LOSS="${TC_LOSS:-loss 0.5% 25%}"
        RATE="${TC_RATE:-50mbit}"
        ;;
    *)
        echo "Unknown profile: $PROFILE"
        echo "Usage: $0 [deterministic|mild|moderate|harsh|custom]"
        exit 1
        ;;
esac

echo "TC Profile: $PROFILE"
echo "  Delay: $DELAY"
echo "  Loss:  $LOSS"
echo "  Rate:  $RATE"

# Egress on enp0s8 (C→S ACK path): HTB rate limit + netem
tc qdisc add dev "$IFACE" root handle 1: htb default 10
tc class add dev "$IFACE" parent 1: classid 1:10 htb rate "$RATE"
tc qdisc add dev "$IFACE" parent 1:10 handle 10: netem delay $DELAY $LOSS

# Ingress on enp0s8 via IFB (S→C data path): netem only (same delay, no rate limit)
tc qdisc add dev "$IFB" root handle 1: netem delay $DELAY $LOSS

echo "TC rules applied."
tc qdisc show dev "$IFACE"
tc qdisc show dev "$IFB"
