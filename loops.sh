#!/usr/bin/env bash
# A program with LOOPS short parallel loops in quick turn, on a one-server virtax: left to itself, or, with ALWAYS=1, forked for each.
cd "$(dirname "$0")" && LOOPS=${LOOPS:-100} exec ./programs.sh
