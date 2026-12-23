#!/usr/bin/env bash
# A one-server virtax, and a machine on it that forks itself ROUNDS times.
cd "$(dirname "$0")" && . ./one-server.sh
run "$addr:5000" x86-64 0
