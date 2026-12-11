#!/bin/bash
# Double-click this file in Finder to install TeraMac.
cd "$(dirname "$0")" && bash ./install.sh
echo
read -r -p "Press Return to close this window." _ || true
