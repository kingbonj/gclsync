# SPDX-License-Identifier: GPL-3.0-or-later
import sys

if sys.argv[1:] == ["--check"]:
    from .legacy import inspect, report

    print(report(inspect()))
else:
    from . import diagnostics

    diagnostics.install()
    from .app import main

    raise SystemExit(main())
