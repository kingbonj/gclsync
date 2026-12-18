#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
set -eu
exec /usr/bin/python3 -IB "$(/usr/bin/dirname -- "$0")/desktop.py" uninstall
