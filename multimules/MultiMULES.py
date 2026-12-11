#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MultiMULES launcher.

Run from the directory that also contains the ``imes_libs`` package (or
the flat instrument modules):

    python MultiMULES.py

Order matters here: the Qt shim must be registered in sys.modules and the
matplotlib backend pinned to TkAgg *before* any imes_libs module is
imported, because those modules import PyQt5 and matplotlib.pyplot at
module level.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# also allow running next to an existing IMES checkout that keeps the
# instrument modules inside imes_libs/
sys.path.insert(0, os.path.join(HERE, 'imes_libs'))

import matplotlib
matplotlib.use('TkAgg')

from multimules.qt_shim import install
install()                       # fake PyQt5 goes live before imes_libs

from multimules.app import run

if __name__ == '__main__':
    run()
