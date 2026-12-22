#!/bin/bash
# VertiGuard · CPU, memory, disks, uptime and the processes using most memory -> one-line JSON
set -uo pipefail
# shellcheck source=lib/common.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"

# Every number below is checked with is_uint / is_num before $(( )) or the JSON (see lib/common.sh),
# and 10# keeps a leading zero from being read as octal. bash does the sums, not awk: the one that Debian
# and Ubuntu bring (mawk) can't write numbers over 2147483647, which is 2 GB.

# Current CPU use: two samples of /proc/stat half a second apart.
cpu_sample() {  # prints the total time and the idle one (idle and iowait, the 4th and the 5th) since the server started
  local times n total=0
  read -ra times </proc/stat
  for n in "${times[@]:1}"; do is_uint "$n" && total=$((total + 10#$n)); done
  echo "$total $((10#${times[4]:-0} + 10#${times[5]:-0}))"
}
read -r t1 i1 < <(cpu_sample)
sleep 0.5
read -r t2 i2 < <(cpu_sample)
cpu=0
if is_uint "$t1" && is_uint "$i1" && is_uint "$t2" && is_uint "$i2" && ((t2 > t1)); then
  cpu=$((100 * ((t2 - t1) - (i2 - i1)) / (t2 - t1)))
fi

read -r load1 load5 load15 _ < /proc/loadavg
is_num "$load1" || load1=0
is_num "$load5" || load5=0
is_num "$load15" || load15=0
cores=$(nproc 2>/dev/null)
is_uint "$cores" || cores=1
uptime_s=$(cut -d. -f1 /proc/uptime)
is_uint "$uptime_s" || uptime_s=0
mem_total=0 mem_available=0 swap_total=0 swap_free=0
while read -r name kb _; do
  is_uint "$kb" || continue
  case $name in
    MemTotal:) mem_total=$((10#$kb * 1024)) ;;
    MemAvailable:) mem_available=$((10#$kb * 1024)) ;;
    SwapTotal:) swap_total=$((10#$kb * 1024)) ;;
    SwapFree:) swap_free=$((10#$kb * 1024)) ;;
  esac
done </proc/meminfo

# No device column: a device or FUSE name picked by a user can't shift the fields, and the mount point
# (which may have spaces) is the last one. Lines whose numbers don't check out are skipped.
disks=""
while read -r size used pct ipct mount; do
  case $mount in /boot | /boot/*) continue ;; esac
  is_uint "$size" && is_uint "$used" && [[ $pct =~ ^[0-9]+%$ ]] || continue
  # Inodes run out too (millions of small files), with space to spare. Some file systems have no limit: "-".
  [[ $ipct =~ ^[0-9]+%$ ]] || ipct=0
  pct=${pct%\%} ipct=${ipct%\%}
  disks="$disks{\"mount\":$(json_str "$mount"),\"size\":$((10#$size * 1024)),\"used\":$((10#$used * 1024)),\"pct\":$((10#$pct)),\"inodes_pct\":$((10#$ipct))},"
done < <(df -k --output=size,used,pcent,ipcent,target -x tmpfs -x devtmpfs -x overlay -x squashfs -x efivarfs 2>/dev/null | tail -n +2)

procs=""
while read -r rss pcpu comm; do
  is_uint "$rss" && is_num "$pcpu" || continue
  procs="$procs{\"name\":$(json_str "$comm"),\"rss\":$((10#$rss * 1024)),\"cpu\":$pcpu},"
done < <(ps -eo rss=,pcpu=,comm= --sort=-rss | head -5)

os=$(sed -n 's/^PRETTY_NAME="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' /etc/os-release 2>/dev/null)
printf '{"ts":"%s","host":%s,"os":%s,"kernel":%s,"uptime_s":%s,"cpu_pct":%s,"cores":%s,"load":[%s,%s,%s],"mem_total":%s,"mem_available":%s,"swap_total":%s,"swap_free":%s,"disks":[%s],"top":[%s]}\n' \
  "$(now)" "$(json_str "$(hostname -s)")" "$(json_str "$os")" "$(json_str "$(uname -r)")" "$uptime_s" \
  "$cpu" "$cores" "$load1" "$load5" "$load15" "$mem_total" "$mem_available" "$swap_total" "$swap_free" \
  "${disks%,}" "${procs%,}"
