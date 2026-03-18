#!/bin/bash
# Analyze all runs of an experiment
# Usage: ./analyze_experiment.sh <experiment_dir> [--threshold 100] [--server-ip 192.168.57.10]
#
# For each run_XXX subdirectory, this script:
#   1. Runs packet size distribution analysis (Step 0)
#   2. Parses qlog for ground truth (Step 1)
#   3. Runs cwnd estimator (Step 3)
#   4. Runs validation (Step 4)

set -e

EXPDIR="${1:?Usage: $0 <experiment_dir> [--threshold N] [--server-ip IP]}"
shift

THRESHOLD=100
SERVER_IP="192.168.57.10"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --threshold) THRESHOLD="$2"; shift 2 ;;
        --server-ip) SERVER_IP="$2"; shift 2 ;;
        *) echo "Unknown option: $1"; exit 1 ;;
    esac
done

BASEDIR="$(cd "$(dirname "$0")/.." && pwd)"
ESTIMATOR="$BASEDIR/estimator"
ANALYSIS="$BASEDIR/analysis"

echo "Analyzing experiment: $EXPDIR"
echo "Threshold: $THRESHOLD bytes | Server IP: $SERVER_IP"
echo ""

# Process each run
for RUNDIR in "$EXPDIR"/run_*; do
    [ -d "$RUNDIR" ] || continue
    RUN=$(basename "$RUNDIR")
    echo "=== $RUN ==="

    # Find router pcap (prefer router_s8 = post-shaping view)
    PCAP=""
    if [ -f "$RUNDIR/router_s8.pcap" ]; then
        PCAP="$RUNDIR/router_s8.pcap"
    elif [ -f "$RUNDIR/router_s3.pcap" ]; then
        PCAP="$RUNDIR/router_s3.pcap"
    fi

    if [ -z "$PCAP" ]; then
        echo "  No router pcap found, skipping"
        continue
    fi

    echo "  pcap: $PCAP"

    # Step 0: Packet size distribution
    echo "  [Step 0] Packet size distribution..."
    python3 "$ANALYSIS/packet_size_distribution.py" "$PCAP" \
        --server-ip "$SERVER_IP" \
        --threshold "$THRESHOLD" \
        -o "$RUNDIR/size_distribution.png" 2>&1 | sed 's/^/    /'

    # Step 1: Parse qlog (if available)
    QLOG=$(find "$RUNDIR" -name "*.qlog" -o -name "*.sqlog" 2>/dev/null | head -1)
    TRUTH_CSV=""
    if [ -n "$QLOG" ]; then
        echo "  [Step 1] Parsing qlog: $QLOG..."
        python3 "$ESTIMATOR/qlog_parser.py" "$QLOG" \
            -o "$RUNDIR/ground_truth_cwnd.csv" \
            --print-summary 2>&1 | sed 's/^/    /'
        TRUTH_CSV="$RUNDIR/ground_truth_cwnd.csv"
    else
        echo "  [Step 1] No qlog found, skipping ground truth"
    fi

    # Step 3: Run cwnd estimator
    echo "  [Step 3] Running cwnd estimator..."
    python3 "$ESTIMATOR/cwnd_estimator.py" "$PCAP" \
        --server-ip "$SERVER_IP" \
        --threshold "$THRESHOLD" \
        --method both \
        -o "$RUNDIR/$(basename "$PCAP" .pcap)" 2>&1 | sed 's/^/    /'

    # Step 4: Validation (if ground truth available)
    if [ -n "$TRUTH_CSV" ]; then
        EST_FILES=$(ls "$RUNDIR"/*_cwnd_*.csv 2>/dev/null | grep -v ground_truth || true)
        if [ -n "$EST_FILES" ]; then
            echo "  [Step 4] Validating..."
            python3 "$ANALYSIS/validate_cwnd.py" \
                --truth "$TRUTH_CSV" \
                --estimates $EST_FILES \
                -o "$RUNDIR/cwnd_validation.png" 2>&1 | sed 's/^/    /'
        fi
    fi

    echo ""
done

echo "Analysis complete. Results in: $EXPDIR"
