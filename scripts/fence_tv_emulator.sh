#!/usr/bin/env bash
# Disposable GitHub runner only. Install before any APK instrumentation; keep
# emulator ADB and in-app fixture traffic on loopback. Host build tooling stays online.
set -euo pipefail
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
mountpoint -q /sys/fs/cgroup
test -e /sys/fs/cgroup/cgroup.controllers

group=av-tv-test
group_path="/sys/fs/cgroup/$group"
sudo mkdir "$group_path"
sudo iptables -I OUTPUT 1 -m cgroup --path "$group" ! -o lo -j REJECT
sudo ip6tables -I OUTPUT 1 -m cgroup --path "$group" ! -o lo -j REJECT

qemu=0
for proc in /proc/[0-9]*; do
    exe=$(readlink "$proc/exe") || continue
    case "${exe##*/}" in
        qemu-system-*) qemu=$((qemu + 1)) ;;
        netsimd|netsim|modem_simulator) ;;
        *) continue ;;
    esac
    echo "${proc##*/}" | sudo tee "$group_path/cgroup.procs" > /dev/null
    grep -Fx "0::/$group" "$proc/cgroup"
    echo "Fenced emulator process: ${exe##*/}"
done

test "$qemu" -eq 1
sudo iptables -C OUTPUT -m cgroup --path "$group" ! -o lo -j REJECT
sudo ip6tables -C OUTPUT -m cgroup --path "$group" ! -o lo -j REJECT
