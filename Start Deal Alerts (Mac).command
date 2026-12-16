#!/bin/bash
cd "$(dirname "$0")"
echo "Deal alerts are running. Leave this window open; close it to stop."
python3 vinted_scout.py watch --every 10
read -p "Press Enter to close..."
