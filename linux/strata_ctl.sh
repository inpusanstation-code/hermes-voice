#!/usr/bin/env bash
# Strata (35B) on/off on Linux, the same actions as Windows' Strata_Control.ps1: on | off | status | auto | manual.
# The 35B and the 9B don't fit on the 12 GB card together: 'on' stops the 9B first, 'off' starts it again.
# The voice app calls this through config.json "strata_control_cmd" ("스트라타 켜 줘"); the new-model teacher
# scripts use it on 127.0.0.1:8080 like on Windows.
set -u
ready() { curl -sf -m 3 http://127.0.0.1:8080/v1/models >/dev/null 2>&1; }
running() { systemctl --user is-active -q strata.service; }
case "${1:-status}" in
  on)
    if running; then echo "already running mode=manual"; exit 0; fi
    systemctl --user stop conductor-9b.service
    systemctl --user start strata.service
    for _ in $(seq 150); do ready && { echo "started mode=manual"; exit 0; }; running || break; sleep 2; done
    echo "failed to start (journalctl --user -u strata)"; systemctl --user start conductor-9b.service; exit 1 ;;
  off)
    if ! running; then echo "already stopped mode=manual"; systemctl --user start conductor-9b.service; exit 0; fi
    systemctl --user stop strata.service
    systemctl --user start conductor-9b.service
    echo "stopped mode=manual" ;;
  auto|manual) echo "mode=manual" ;;   # no game watcher on Linux: always by hand
  *) if running && ready; then echo "running=yes mode=manual"; else echo "running=no mode=manual"; fi ;;
esac
