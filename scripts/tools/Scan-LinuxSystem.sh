#!/usr/bin/env bash
# Scan-LinuxSystem.sh: Phoenix live scan of a running Linux system.
#
# For the Arch family (Arch, EndeavourOS, CachyOS, Manjaro) and the Debian family
# (Debian, Ubuntu, Mint, Raspberry Pi OS). Run it as root to see everything:
#
#   sudo bash Scan-LinuxSystem.sh                 full scan, report on standard output
#   sudo bash Scan-LinuxSystem.sh --quick         hash only programs, libraries and /etc
#   sudo bash Scan-LinuxSystem.sh --tsv           findings only, as a tab-separated table
#   sudo bash Scan-LinuxSystem.sh --deep          also run rkhunter, chkrootkit, lynis and
#                                                 ClamAV where they are installed
#   sudo bash Scan-LinuxSystem.sh --install-scanners   install those four first
#
# From another machine, with nothing left on the target:
#
#   ssh user@box 'sudo bash -s' < Scan-LinuxSystem.sh > report.txt
#
# It only reads. The one exception is --install-scanners, which installs packages. Its
# working files go in a private folder under /tmp that is removed when it ends.
#
# What it cannot do: it asks the running kernel, so a rootkit in that kernel can lie to
# it. It compares several views of the same thing to catch the common ones, but a clean
# result here means "nothing ordinary found", not "proven clean". For certainty, boot
# other media and scan the disk from outside (docs/ANALYZE.md).
#
# Findings are HIGH (a strong sign something is wrong), MED (look at it) or INFO
# (context). The exit code is 2 with any HIGH, 1 with any MED, else 0.

main() {
export LC_ALL=C
export PATH="/usr/sbin:/usr/bin:/sbin:/bin"

QUICK=0; DEEP=0; INSTALL=0; TSV=0; DAYS=30
while [ $# -gt 0 ]; do
  case $1 in
    --quick) QUICK=1 ;;
    --deep) DEEP=1 ;;
    --install-scanners) INSTALL=1; DEEP=1 ;;
    --tsv) TSV=1 ;;
    --days) shift; DAYS=${1:-30} ;;
    -h|--help) sed -n '2,27p' "$0" 2>/dev/null; return 0 ;;
    *) echo "unknown option: $1" >&2; return 64 ;;
  esac
  shift
done

T=$(mktemp -d /tmp/phoenix-scan.XXXXXX 2>/dev/null) || { echo "cannot make a working folder in /tmp" >&2; return 70; }
trap 'rm -rf "$T"' EXIT
: > "$T/findings"
if [ "$TSV" = 1 ]; then exec 3>&1 1>/dev/null; fi

have() { command -v "$1" >/dev/null 2>&1; }
if have timeout; then t() { local s=$1; shift; timeout "$s" "$@"; }; else t() { shift; "$@"; }; fi
sec() { printf '\n==== %s ====\n' "$*"; }
cap() { awk -v n="${1:-150}" 'NR<=n{print} END{if(NR>n) printf "  ... %d more lines not shown\n", NR-n}'; }
first() { head -n "${1:-5}" | paste -sd'|' - | sed 's/|/ | /g'; }
count() { grep -c . "$1" 2>/dev/null || true; }
finding() {
  local d=${4:-}
  d=${d//$'\t'/ }; d=${d//$'\n'/ | }
  printf '%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "${d:0:500}" >> "$T/findings"
}

ROOT=0; [ "$(id -u)" = 0 ] && ROOT=1
FAMILY=unknown
if have pacman; then FAMILY=arch; elif have dpkg; then FAMILY=debian; fi

# Merged-/usr systems reach one file by several names. Everything is compared by its real one.
NORM=()
for l in /bin /sbin /lib /lib64 /lib32 /libx32 /usr/sbin /usr/lib64; do
  if [ -L "$l" ]; then
    tgt=$(readlink -f "$l")
    [ -n "$tgt" ] && NORM+=(-e "s#^$l/#$tgt/#")
  fi
done
[ ${#NORM[@]} -eq 0 ] && NORM=(-e 's#^/#/#')
norm() { sed "${NORM[@]}"; }

# Accounts a person uses, as name:home lines. Root is included.
awk -F: '($3==0 || ($3>=1000 && $3<65000)) && $6!="" && $6!="/" {print $1":"$6}' /etc/passwd > "$T/homes"

# ----------------------------------------------------------------------------------------
sec "System"
# ----------------------------------------------------------------------------------------
echo "host:     $(uname -n)"
echo "os:       $(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"
echo "family:   $FAMILY"
echo "kernel:   $(uname -srm)"
echo "scanned:  $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "uptime:   $(uptime 2>/dev/null | sed 's/^ *//')"
echo "as root:  $([ $ROOT = 1 ] && echo yes || echo no)"
echo "cmdline:  $(cat /proc/cmdline 2>/dev/null)"
for f in sys_vendor product_name board_vendor board_name bios_vendor bios_version bios_date; do
  [ -r /sys/class/dmi/id/$f ] && printf '%-9s %s\n' "$f:" "$(cat /sys/class/dmi/id/$f 2>/dev/null)"
done | sed 's/^/dmi /'
[ $ROOT = 1 ] || finding MED scan "Not run as root" "Other accounts' processes, the password file, raw sockets and most of the file checks were skipped. Run it again with sudo."
[ "$FAMILY" = unknown ] && finding MED scan "Neither pacman nor dpkg found" "Package checks were skipped; the rest still ran."

if [ -d /sys/firmware/efi ]; then
  sb=unknown
  for v in /sys/firmware/efi/efivars/SecureBoot-*; do
    [ -r "$v" ] && sb=$(od -An -tu1 -j4 -N1 "$v" 2>/dev/null | tr -d ' ')
  done
  case $sb in 1) sbw=on ;; 0) sbw=off ;; *) sbw=unknown ;; esac
  echo "boot:     UEFI, Secure Boot $sbw"
  [ "$sbw" = off ] && finding INFO boot "Secure Boot is off" "Nothing checks the boot loader or kernel before they run. Normal on most Linux desktops."
else
  echo "boot:     legacy BIOS"
fi
if grep -Eq '(^| )(init|rdinit)=' /proc/cmdline 2>/dev/null; then
  finding HIGH boot "Kernel was told to start a different first program" "$(cat /proc/cmdline)"
fi

taint=$(cat /proc/sys/kernel/tainted 2>/dev/null || echo 0)
echo "taint:    $taint"
if [ "${taint:-0}" != 0 ]; then
  tw=""
  [ $((taint & 1)) -ne 0 ] && tw+="closed-source module loaded; "
  [ $((taint & 2)) -ne 0 ] && tw+="a module was force-loaded; "
  [ $((taint & 4096)) -ne 0 ] && tw+="module built outside the kernel tree; "
  [ $((taint & 8192)) -ne 0 ] && tw+="unsigned module loaded; "
  [ $((taint & 128)) -ne 0 ] && tw+="the kernel has crashed (oops) since boot; "
  [ $((taint & 16)) -ne 0 ] && tw+="hardware reported a machine check error; "
  [ $((taint & 32)) -ne 0 ] && tw+="bad memory page found; "
  sev=INFO; [ $((taint & 2)) -ne 0 ] && sev=MED
  finding $sev kernel "Kernel taint flag is $taint" "${tw:-see the tainted-kernels list in the kernel documentation}"
fi

# ----------------------------------------------------------------------------------------
sec "Hardware"
# ----------------------------------------------------------------------------------------
echo "-- USB devices (removable = the port says it is an outside port) --"
: > "$T/usb.kbd"
for d in /sys/bus/usb/devices/*; do
  [ -f "$d/idVendor" ] || continue
  name=${d##*/}
  [ "$(cat "$d/bDeviceClass" 2>/dev/null)" = 09 ] && continue
  ids="$(cat "$d/idVendor"):$(cat "$d/idProduct")"
  label="$(cat "$d/manufacturer" 2>/dev/null) $(cat "$d/product" 2>/dev/null)"
  ifs=""; kbd=0; stor=0
  for i in "$d/$name":*; do
    [ -f "$i/bInterfaceClass" ] || continue
    ic=$(cat "$i/bInterfaceClass"); ip=$(cat "$i/bInterfaceProtocol" 2>/dev/null)
    drv=""; [ -L "$i/driver" ] && drv=$(basename "$(readlink "$i/driver")")
    ifs+="$ic${drv:+($drv)} "
    [ "$ic" = 03 ] && [ "$ip" = 01 ] && kbd=1
    [ "$ic" = 08 ] && stor=1
  done
  printf '%-10s %s  %-40s  removable=%s  speed=%s  interfaces: %s\n' "$name" "$ids" "${label:0:40}" \
    "$(cat "$d/removable" 2>/dev/null || echo '?')" "$(cat "$d/speed" 2>/dev/null)" "$ifs"
  [ $kbd = 1 ] && echo "$ids $label (port $name)" >> "$T/usb.kbd"
  [ $stor = 1 ] && finding INFO hardware "USB storage attached" "$ids $label (port $name)"
done
n=$(count "$T/usb.kbd")
if [ "$n" -gt 0 ]; then
  finding INFO hardware "$n USB device(s) can type keystrokes" "Match each to something you can see plugged in; a hidden one is how a keystroke injector or key logger shows up. $(first 8 < "$T/usb.kbd")"
fi
have lsusb && { echo "-- lsusb --"; lsusb 2>/dev/null | cap 60; }

echo "-- PCI devices --"
if have lspci; then lspci -nnk 2>/dev/null | cap 220
else
  for d in /sys/bus/pci/devices/*; do
    drv=""; [ -L "$d/driver" ] && drv=$(basename "$(readlink "$d/driver")")
    echo "${d##*/} class=$(cat "$d/class") id=$(cat "$d/vendor"):$(cat "$d/device") driver=${drv:--}"
  done | cap 120
fi

echo "-- Network hardware --"
for n in /sys/class/net/*; do
  ifn=${n##*/}; [ "$ifn" = lo ] && continue
  kind=wired; { [ -d "$n/wireless" ] || [ -d "$n/phy80211" ]; } && kind=wifi
  bus=virtual; drv=-
  if [ -e "$n/device" ]; then
    bus=$(basename "$(readlink -f "$n/device/subsystem" 2>/dev/null)")
    drv=$(basename "$(readlink -f "$n/device/driver" 2>/dev/null)")
  fi
  echo "$ifn  kind=$kind  bus=$bus  driver=$drv  mac=$(cat "$n/address" 2>/dev/null)  state=$(cat "$n/operstate" 2>/dev/null)"
  [ "$kind" = wifi ] && finding INFO hardware "Wi-Fi adapter present: $ifn" "bus $bus, driver $drv"
  [ "$bus" = usb ] && finding MED hardware "USB network adapter present: $ifn" "driver $drv. A phone sharing its connection looks like this; so does a planted network tap."
  case $drv in cdc_mbim|qmi_wwan|cdc_wdm|option|sierra_net|huawei_cdc_ncm) finding MED hardware "Cellular modem present: $ifn" "driver $drv. It can reach the internet without your router." ;; esac
done
for b in /sys/class/bluetooth/hci*; do [ -e "$b" ] && finding INFO hardware "Bluetooth adapter present: ${b##*/}" ""; done
for w in /sys/class/wwan/*; do [ -e "$w" ] && finding MED hardware "Cellular modem present: ${w##*/}" "It can reach the internet without your router."; done
have rfkill && { echo "-- rfkill --"; rfkill list 2>/dev/null | cap 40; }
for b in /sys/bus/thunderbolt/devices/*; do [ -e "$b/device_name" ] && finding INFO hardware "Thunderbolt device: $(cat "$b/vendor_name" 2>/dev/null) $(cat "$b/device_name" 2>/dev/null)" "Thunderbolt devices can read memory directly."; done

echo "-- Things that act as a keyboard, mouse or other input --"
for i in /sys/class/input/input*; do
  [ -r "$i/name" ] || continue
  echo "$(cat "$i/name")  phys=$(cat "$i/phys" 2>/dev/null)  ev=$(cat "$i/capabilities/ev" 2>/dev/null)"
done | cap 80
echo "-- Cameras and sound --"
for v in /sys/class/video4linux/*; do [ -r "$v/name" ] && echo "camera: $(cat "$v/name")"; done | sort -u
cat /proc/asound/cards 2>/dev/null | cap 30
echo "-- Disks --"
have lsblk && lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL,TRAN 2>/dev/null | cap 80

# ----------------------------------------------------------------------------------------
sec "Health"
# ----------------------------------------------------------------------------------------
df -hT -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null | cap 40
df -P -x tmpfs -x devtmpfs -x overlay -x squashfs 2>/dev/null | awk 'NR>1 && $5+0>=90 {print $6" is "$5" full"}' > "$T/full"
[ -s "$T/full" ] && finding MED health "Disk nearly full" "$(first 5 < "$T/full")"
free -h 2>/dev/null
if have smartctl && [ $ROOT = 1 ]; then
  for dsk in /dev/sd? /dev/nvme?n1; do
    [ -b "$dsk" ] || continue
    h=$(t 20 smartctl -H "$dsk" 2>/dev/null | grep -Ei 'overall-health|SMART Health Status' | sed 's/.*: *//')
    echo "smart $dsk: ${h:-no answer}"
    case $h in PASSED|OK|"") ;; *) finding HIGH health "Disk $dsk reports it is failing" "$h" ;; esac
  done
else
  echo "smart: smartctl not installed or not root, disk health not read"
fi
if have systemctl; then
  t 20 systemctl --failed --no-legend --no-pager 2>/dev/null > "$T/failed"
  [ -s "$T/failed" ] && { cat "$T/failed"; finding MED health "$(count "$T/failed") service(s) failed" "$(awk '{print $1=="●"?$2:$1}' "$T/failed" | first 8)"; }
fi
if have journalctl; then
  echo "-- Errors this boot --"
  t 40 journalctl -b -p 3 -q --no-pager 2>/dev/null | tail -n 60
  t 40 journalctl -k -b -q --no-pager 2>/dev/null | grep -Ei 'I/O error|ata[0-9.]+: (failed|error)|Machine check|EDAC.*error|Out of memory|segfault at|nvme.*timeout|Hardware Error' > "$T/kerr"
  [ -s "$T/kerr" ] && finding MED health "Kernel logged $(count "$T/kerr") hardware or memory error(s) this boot" "$(tail -n 4 "$T/kerr" | first 4)"
fi
have sensors && { echo "-- Temperatures --"; t 10 sensors 2>/dev/null | cap 60; }

# ----------------------------------------------------------------------------------------
sec "Packages"
# ----------------------------------------------------------------------------------------
case $FAMILY in
  arch) pacman -Qlq 2>/dev/null | sed 's#/$##' ;;
  debian) cat /var/lib/dpkg/info/*.list 2>/dev/null ;;
esac | norm | sort -u > "$T/owned"
echo "paths owned by packages: $(count "$T/owned")"
unowned() { norm | sort -u | comm -23 - "$T/owned"; }

: > "$T/suid.expected"
now=$(date +%s)
if [ "$FAMILY" = arch ]; then
  echo "installed packages: $(pacman -Qq 2>/dev/null | grep -c .)"
  echo "-- Repositories --"
  awk '/^\[.*\]/{s=$0} /^[[:space:]]*(SigLevel|Server|Include)[[:space:]]*=/{print s, $0}' /etc/pacman.conf 2>/dev/null | cap 40
  grep -Eq '^[[:space:]]*SigLevel[[:space:]]*=.*(Never|TrustAll)' /etc/pacman.conf 2>/dev/null &&
    finding MED packages "pacman accepts unsigned or untrusted packages" "$(grep -E '^[[:space:]]*SigLevel' /etc/pacman.conf | first 4)"
  echo "-- Packages from outside the repositories (AUR or hand-installed) --"
  pacman -Qm 2>/dev/null > "$T/foreign"; cap 80 < "$T/foreign"
  [ -s "$T/foreign" ] && finding INFO packages "$(count "$T/foreign") package(s) from outside the repositories" "$(awk '{print $1}' "$T/foreign" | first 15)"
  echo "-- Recent package changes --"
  grep -aE '\] \[ALPM\] (installed|upgraded|removed|downgraded)' /var/log/pacman.log 2>/dev/null | tail -n 40
  last=$(grep -a 'starting full system upgrade' /var/log/pacman.log 2>/dev/null | tail -n 1 | sed 's/^\[\([^]]*\)\].*/\1/')
  if [ -n "$last" ]; then
    ls=$(date -d "$last" +%s 2>/dev/null || echo 0)
    age=$(( (now - ls) / 86400 ))
    echo "last full upgrade: $last ($age days ago)"
    [ "$ls" != 0 ] && [ "$age" -gt 30 ] && finding MED packages "No full update in $age days" "Last one: $last. Known holes fixed since then are still open here."
  fi
  [ -d "/usr/lib/modules/$(uname -r)" ] || finding INFO packages "Kernel was updated but the box has not restarted" "The running kernel's modules are gone from disk, so loaded modules could not be checked against packages."

  echo "-- Files checked against their packages --"
  for m in /var/lib/pacman/local/*/mtree; do
    gzip -dc "$m" 2>/dev/null || zstd -dc "$m" 2>/dev/null
  done | awk -v hashes="$T/hashes.raw" -v suid="$T/suid.raw" '
    /^\/set/ { for (i=2;i<=NF;i++) { if ($i ~ /^mode=/) dm=substr($i,6); if ($i ~ /^type=/) dt=substr($i,6) } next }
    /^\.\// {
      p=substr($1,2); ty=dt; mo=dm; sha=""
      for (i=2;i<=NF;i++) { if ($i ~ /^type=/) ty=substr($i,6); else if ($i ~ /^mode=/) mo=substr($i,6); else if ($i ~ /^sha256digest=/) sha=substr($i,14) }
      if (p ~ /^\/\.[A-Z]+$/) next
      if (index(p, "\\")) { skipped++; next }
      if (ty=="file" && sha!="") print sha "  " p > hashes
      if (ty=="file" && length(mo)==4 && mo ~ /^[2467]/) print p > suid
    }
    END { printf "paths with unusual characters skipped: %d\n", skipped+0 }'
  [ -f "$T/suid.raw" ] && norm < "$T/suid.raw" | sort -u > "$T/suid.expected"
  if [ -s "$T/hashes.raw" ]; then
    if [ $QUICK = 1 ]; then
      grep -E '  /(usr/bin/|usr/lib/.*\.so|usr/lib/systemd/|usr/lib/security/|usr/lib/udev/|etc/)' "$T/hashes.raw" > "$T/hashes"
    else
      cp "$T/hashes.raw" "$T/hashes"
    fi
    echo "hashing $(count "$T/hashes") files (this is the slow part)"
    t 3600 sha256sum -c --quiet "$T/hashes" > "$T/hash.out" 2>/dev/null
    grep ': FAILED open or read$' "$T/hash.out" | sed 's/: FAILED open or read$//' > "$T/pkg.missing"
    grep ': FAILED$' "$T/hash.out" | sed 's/: FAILED$//' > "$T/pkg.changed"
  fi
elif [ "$FAMILY" = debian ]; then
  echo "installed packages: $(dpkg-query -W -f='${Package}\n' 2>/dev/null | grep -c .)"
  echo "-- Repositories --"
  grep -rhE '^[[:space:]]*(deb|deb-src|URIs|Suites|Types|Trusted)[: ]' /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null | cap 60
  grep -rqiE 'trusted=yes|^Trusted:[[:space:]]*yes' /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null &&
    finding MED packages "apt trusts a repository without checking signatures" "$(grep -rliE 'trusted=yes|^Trusted:[[:space:]]*yes' /etc/apt/sources.list /etc/apt/sources.list.d/ 2>/dev/null | first 4)"
  echo "-- Packages from outside the repositories --"
  t 60 apt list --installed 2>/dev/null | grep -E 'installed,local\]' > "$T/foreign"; cap 80 < "$T/foreign"
  [ -s "$T/foreign" ] && finding INFO packages "$(count "$T/foreign") package(s) from outside the repositories" "$(sed 's#/.*##' "$T/foreign" | first 15)"
  echo "-- Recent package changes --"
  grep -hE ' (install|upgrade|remove|purge) ' /var/log/dpkg.log 2>/dev/null | tail -n 40
  if [ -f /var/log/dpkg.log ]; then
    age=$(( (now - $(stat -c %Y /var/log/dpkg.log)) / 86400 ))
    echo "last package change: $age days ago"
    [ "$age" -gt 30 ] && finding MED packages "No package change in $age days" "Known holes fixed since then are still open here."
  fi
  [ -f /var/run/reboot-required ] && finding INFO packages "A restart is waiting to finish an update" ""
  echo "-- Files checked against their packages --"
  t 3600 dpkg --verify 2>/dev/null > "$T/dpkg.verify"
  awk '$1=="missing" {print $NF}' "$T/dpkg.verify" > "$T/pkg.missing"
  awk '$1!="missing" && $1 ~ /5/ {print $NF}' "$T/dpkg.verify" > "$T/pkg.changed"
fi

if [ -f "$T/pkg.changed" ]; then
  # Caches that a package ships and its own install hook then rewrites.
  grep -vE '(/plugins\.dat|\.cache)$' "$T/pkg.changed" > "$T/pkg.changed.f"; mv "$T/pkg.changed.f" "$T/pkg.changed"
  grep -E '^/(usr/(bin|sbin|lib|lib32|lib64|libexec)|bin|sbin|lib|lib64)/' "$T/pkg.changed" | grep -vx '/usr/lib/os-release' > "$T/chg.prog"
  grep -E '^/(etc|var)/' "$T/pkg.changed" > "$T/chg.conf"
  grep -vE '^/(usr/(bin|sbin|lib|lib32|lib64|libexec)|bin|sbin|lib|lib64|etc|var)/' "$T/pkg.changed" > "$T/chg.other"
  echo "changed programs and libraries: $(count "$T/chg.prog")"; cap 100 < "$T/chg.prog"
  echo "changed settings files (usually you or the installer): $(count "$T/chg.conf")"; cap 100 < "$T/chg.conf"
  echo "changed other files: $(count "$T/chg.other")"; cap 60 < "$T/chg.other"
  echo "missing files: $(count "$T/pkg.missing")"; cap 30 < "$T/pkg.missing"
  head -n 25 "$T/chg.prog" | while read -r f; do
    finding HIGH packages "Program or library does not match its package: $f" "Someone replaced it, or the disk is corrupting data. Reinstall the package that owns it and scan again."
  done
  n=$(count "$T/chg.prog"); [ "$n" -gt 25 ] && finding HIGH packages "$((n - 25)) more programs or libraries do not match their packages" "See the Packages part of the report."
  [ -s "$T/chg.other" ] && finding MED packages "$(count "$T/chg.other") other packaged file(s) changed" "$(first 6 < "$T/chg.other")"
  [ -s "$T/chg.conf" ] && finding INFO packages "$(count "$T/chg.conf") settings file(s) differ from the packaged copy" "$(first 12 < "$T/chg.conf")"
  [ -s "$T/pkg.missing" ] && finding INFO packages "$(count "$T/pkg.missing") packaged file(s) are missing or unreadable" "$(first 6 < "$T/pkg.missing")"
fi

if [ -s "$T/owned" ]; then
  echo "-- Files in program folders that no package owns --"
  dirs=()
  for d in /usr/bin /usr/sbin /usr/lib /usr/lib32 /usr/lib64 /usr/libexec; do [ -d "$d" ] && [ ! -L "$d" ] && dirs+=("$d"); done
  t 900 find "${dirs[@]}" -xdev \( -name __pycache__ -o -path '/usr/lib/modules/*/updates' -o -path '/usr/lib/modules/*/extramodules' -o -name node_modules -o -name site-packages -o -name dist-packages \) -prune -o \
    \( -type f -o -type l \) ! -name '*.pyc' ! -name '*.cache' ! -name 'modules.*' ! -name locale-archive ! -name hwdb.bin ! -lname '/etc/alternatives/*' -print 2>/dev/null | unowned > "$T/unowned.sys"
  grep -E '^/usr/s?bin/' "$T/unowned.sys" > "$T/unowned.bin"
  grep -vE '^/usr/s?bin/' "$T/unowned.sys" > "$T/unowned.lib"
  echo "in /usr/bin: $(count "$T/unowned.bin")"; cap 80 < "$T/unowned.bin"
  echo "in library folders: $(count "$T/unowned.lib")"; cap 120 < "$T/unowned.lib"
  head -n 20 "$T/unowned.bin" | while read -r f; do
    finding MED packages "Program no package owns: $f" "$(ls -ld "$f" 2>/dev/null)"
  done
  grep -E '\.so(\.|$)|/security/|/systemd/|/udev/' "$T/unowned.lib" > "$T/unowned.key"
  [ -s "$T/unowned.key" ] && finding MED packages "$(count "$T/unowned.key") library, login-module, service or device-rule file(s) no package owns" "$(first 8 < "$T/unowned.key")"
  n=$(count "$T/unowned.lib"); [ "$n" -gt 0 ] && finding INFO packages "$n file(s) in library folders no package owns" "Caches and hand-installed software look like this. $(first 4 < "$T/unowned.lib")"
  for d in /usr/local/bin /usr/local/sbin /opt; do
    [ -d "$d" ] || continue
    n=$(find "$d" -maxdepth 1 -mindepth 1 2>/dev/null | grep -c .)
    [ "$n" -gt 0 ] && { echo "$d:"; ls -la "$d" 2>/dev/null | cap 30; finding INFO packages "$n item(s) in $d" "$(ls "$d" 2>/dev/null | first 12)"; }
  done
  ls /usr/lib/modules/*/updates/dkms/ /usr/lib/modules/*/extramodules/ 2>/dev/null | cap 30
fi

# ----------------------------------------------------------------------------------------
sec "Accounts and logins"
# ----------------------------------------------------------------------------------------
awk -F: '$3==0 && $1!="root" {print $1}' /etc/passwd > "$T/uid0"
[ -s "$T/uid0" ] && finding HIGH accounts "Account other than root has root's number (UID 0)" "$(first 5 < "$T/uid0")"
echo "-- Accounts that can log in --"
grep -vE ':(/usr)?/s?bin/(nologin|false)$|:/bin/sync$|:/usr/bin/git-shell$' /etc/passwd | awk -F: '{print $1, "uid="$3, $6, $7}' | tee "$T/loginable"
awk '{split($2,a,"="); if (a[2]>0 && a[2]<1000) print $1" ("$4")"}' "$T/loginable" > "$T/sysshell"
[ -s "$T/sysshell" ] && finding MED accounts "System account(s) with a login shell" "$(first 8 < "$T/sysshell")"
if [ $ROOT = 1 ] && [ -r /etc/shadow ]; then
  awk -F: '$2=="" {print $1}' /etc/shadow > "$T/nopass"
  [ -s "$T/nopass" ] && finding HIGH accounts "Account(s) with an empty password" "$(first 8 < "$T/nopass")"
  echo "-- Accounts with a password set --"
  awk -F: '$2 ~ /^\$/ {print $1, "changed day", $3}' /etc/shadow
fi
echo "-- Who can become root --"
grep -E '^(wheel|sudo|admin|root):' /etc/group
if [ $ROOT = 1 ]; then
  grep -rhvE '^[[:space:]]*(#|$)' /etc/sudoers /etc/sudoers.d/ 2>/dev/null | cap 40
  grep -rhE '^[^#]*NOPASSWD' /etc/sudoers /etc/sudoers.d/ 2>/dev/null > "$T/nopasswd"
  [ -s "$T/nopasswd" ] && finding MED accounts "sudo without a password is allowed" "$(first 4 < "$T/nopasswd")"
fi
ls -la /etc/polkit-1/rules.d/ 2>/dev/null | cap 20

echo "-- Keys that can log in over SSH --"
while IFS=: read -r u h; do
  for k in "$h/.ssh/authorized_keys" "$h/.ssh/authorized_keys2"; do
    [ -s "$k" ] || continue
    grep -vE '^[[:space:]]*(#|$)' "$k" | while read -r line; do
      c=$(echo "$line" | awk '{print $NF}')
      echo "$u: ${line:0:60}... $c"
      finding MED access "A key can log in as $u over SSH" "$k: $(echo "$line" | awk '{for(i=1;i<=NF;i++) if ($i ~ /^(ssh-|ecdsa-|sk-)/) {print $i, substr($(i+1),1,24)"...", $(i+2); exit}}')"
    done
  done
  [ -e "$h/.ssh/rc" ] && finding MED access "$u has an SSH login script" "$h/.ssh/rc runs on every SSH login."
done < "$T/homes"
if have sshd && [ $ROOT = 1 ]; then
  echo "-- SSH server settings --"
  t 10 sshd -T 2>/dev/null | grep -E '^(port|permitrootlogin|passwordauthentication|pubkeyauthentication|authorizedkeysfile|authorizedkeyscommand|permitemptypasswords|allowusers|gatewayports) ' | tee "$T/sshd"
  grep -q '^permitemptypasswords yes' "$T/sshd" && finding HIGH access "SSH allows empty passwords" ""
  grep -q '^permitrootlogin yes' "$T/sshd" && finding MED access "SSH lets root log in with a password" ""
  grep -Eq '^authorizedkeyscommand [^n]' "$T/sshd" && finding MED access "SSH asks a program which keys to accept" "$(grep '^authorizedkeyscommand ' "$T/sshd")"
fi
echo "-- Recent logins --"
have last && t 20 last -n 25 2>/dev/null
have lastb && [ $ROOT = 1 ] && { echo "-- Failed logins --"; t 20 lastb -n 15 2>/dev/null; }
who 2>/dev/null
grep -rnE '^[^#]*(pam_exec\.so|auth[[:space:]]+sufficient[[:space:]]+pam_permit\.so)' /etc/pam.d/ 2>/dev/null > "$T/pam"
[ -s "$T/pam" ] && finding MED access "Login rules run a program or let everyone through" "$(first 4 < "$T/pam")"

# ----------------------------------------------------------------------------------------
sec "Things that start on their own"
# ----------------------------------------------------------------------------------------
if [ -s /etc/ld.so.preload ]; then
  finding HIGH startup "/etc/ld.so.preload loads code into every program" "$(first 5 < /etc/ld.so.preload)"
  cat /etc/ld.so.preload
fi
grep -sHnE '^[^#]*\b(LD_PRELOAD|LD_AUDIT|LD_LIBRARY_PATH)=' /etc/environment /etc/profile /etc/profile.d/* /etc/bash.bashrc /etc/zsh/* /etc/environment.d/* /etc/systemd/system.conf /etc/systemd/system.conf.d/* 2>/dev/null > "$T/ldenv"
[ -s "$T/ldenv" ] && finding MED startup "System-wide settings inject a library into programs" "$(first 4 < "$T/ldenv")"

SUSP='(curl|wget)[^|;&]*\|[[:space:]]*(sudo[[:space:]]+)?(ba|z|da)?sh|base64[[:space:]]+(-d|--decode)|/dev/tcp/|(^|[[:space:]/])(nc|ncat|netcat)[[:space:]].*-[a-z]*e[[:space:]]|socat[[:space:]].*exec:|python[0-9.]*[[:space:]]+-c[[:space:]].*socket|LD_PRELOAD=|chattr[[:space:]]+\+i|chmod[[:space:]]+([ugo]*\+s|[2467][0-7][0-7][0-7])[[:space:]]|xmrig|stratum\+tcp|insmod[[:space:]]'
HIDE='history[[:space:]]+-c|unset[[:space:]]+HISTFILE|HISTFILE=/dev/null|HISTSIZE=0'

if have systemctl; then
  echo "-- Services set to start --"
  t 30 systemctl list-unit-files --state=enabled,enabled-runtime --no-legend --no-pager 2>/dev/null | cap 150
  echo "-- Running now --"
  t 30 systemctl list-units --type=service --state=running --no-legend --no-pager 2>/dev/null | cap 120
  echo "-- Timers --"
  t 30 systemctl list-timers --all --no-legend --no-pager 2>/dev/null | cap 60
fi
for d in /etc/systemd/system /usr/lib/systemd/system /etc/systemd/user /usr/lib/systemd/user /usr/local/lib/systemd/system /etc/systemd/system-generators /etc/systemd/user-generators; do
  [ -d "$d" ] && find "$d" -xdev -type f 2>/dev/null
done | unowned > "$T/units"
echo "-- Service files no package owns: $(count "$T/units") --"
head -n 40 "$T/units" | while read -r f; do
  ex=$(grep -hE '^[[:space:]]*(Exec[A-Za-z]*|Environment)=' "$f" 2>/dev/null | first 3)
  echo "$f  $ex"
  finding MED startup "Service file no package owns: $f" "${ex:-no command line in it}"
done
while IFS=: read -r u h; do
  [ -d "$h/.config/systemd/user" ] && find "$h/.config/systemd/user" -type f 2>/dev/null | while read -r f; do
    finding MED startup "$u has a personal service: ${f##*/}" "$(grep -hE '^[[:space:]]*Exec[A-Za-z]*=' "$f" 2>/dev/null | first 2)"
  done
  for f in "$h"/.config/autostart/*.desktop; do
    [ -f "$f" ] && finding INFO startup "$u starts a program at login: ${f##*/}" "$(grep -m1 '^Exec=' "$f" 2>/dev/null)"
  done
  for f in "$h/.bashrc" "$h/.bash_profile" "$h/.bash_login" "$h/.profile" "$h/.zshrc" "$h/.zprofile" "$h/.zshenv" "$h/.xprofile" "$h/.xinitrc" "$h/.config/fish/config.fish"; do
    [ -f "$f" ] || continue
    grep -nE "$SUSP" "$f" 2>/dev/null > "$T/rc"
    [ -s "$T/rc" ] && finding MED startup "$u's shell start file runs something worth reading: $f" "$(first 3 < "$T/rc")"
  done
  for f in "$h/.bash_history" "$h/.zsh_history" "$h/.local/share/fish/fish_history" "$h/.histfile"; do
    if [ -L "$f" ]; then finding MED accounts "$u's command history is redirected" "$f -> $(readlink "$f")"; continue; fi
    [ -f "$f" ] || continue
    grep -aE "$SUSP" "$f" 2>/dev/null | sort -u > "$T/hist"
    [ -s "$T/hist" ] && { echo "-- $f --"; cap 30 < "$T/hist"; finding MED accounts "$u's command history has $(count "$T/hist") line(s) worth reading" "$(first 3 < "$T/hist")"; }
    grep -aE "$HIDE" "$f" 2>/dev/null > "$T/hide"
    [ -s "$T/hide" ] && finding MED accounts "$u's command history shows history being switched off or wiped" "$(first 2 < "$T/hide")"
  done
done < "$T/homes"
for f in /etc/xdg/autostart/*.desktop; do [ -f "$f" ] && echo "$f"; done | unowned > "$T/xdg"
[ -s "$T/xdg" ] && finding MED startup "Login autostart entry no package owns" "$(first 5 < "$T/xdg")"

echo "-- Cron --"
for f in /etc/crontab /etc/anacrontab /etc/cron.d/* /etc/cron.hourly/* /etc/cron.daily/* /etc/cron.weekly/* /etc/cron.monthly/* /etc/rc.local /etc/init.d/*; do [ -f "$f" ] && echo "$f"; done > "$T/cron.all"
cap 60 < "$T/cron.all"
unowned < "$T/cron.all" > "$T/cron.unowned"
while read -r f; do finding MED startup "Scheduled or boot script no package owns: $f" "$(grep -vE '^[[:space:]]*(#|$)' "$f" 2>/dev/null | first 3)"; done < "$T/cron.unowned"
for f in /var/spool/cron/* /var/spool/cron/crontabs/*; do
  [ -f "$f" ] || continue
  echo "$f:"; grep -vE '^[[:space:]]*(#|$)' "$f" 2>/dev/null | cap 20
  finding MED startup "Personal cron table: $f" "$(grep -vE '^[[:space:]]*(#|$)' "$f" 2>/dev/null | first 3)"
done
have atq && [ -n "$(atq 2>/dev/null)" ] && finding MED startup "One-off scheduled job(s) waiting" "$(atq 2>/dev/null | first 5)"

for f in /etc/udev/rules.d/*; do [ -f "$f" ] && echo "$f"; done | unowned > "$T/udev"
while read -r f; do
  r=$(grep -hE 'RUN\+?=' "$f" 2>/dev/null | first 2)
  [ -n "$r" ] && finding MED startup "Device rule no package owns runs a program: $f" "$r" || finding INFO startup "Device rule no package owns: $f" ""
done < "$T/udev"
grep -rnE '^[[:space:]]*install[[:space:]]' /etc/modprobe.d/ 2>/dev/null | grep -vE '/bin/(true|false)[[:space:]]*$' > "$T/modinstall"
[ -s "$T/modinstall" ] && finding MED startup "A module-loading rule runs a command" "$(first 3 < "$T/modinstall")"
for d in /etc/initcpio/hooks /etc/initcpio/install /etc/initramfs-tools/hooks /etc/initramfs-tools/scripts /etc/dracut.conf.d /etc/NetworkManager/dispatcher.d; do
  [ -d "$d" ] && find "$d" -type f 2>/dev/null
done | unowned > "$T/hooks"
[ -s "$T/hooks" ] && finding MED startup "Early-boot or network hook(s) no package owns" "$(first 6 < "$T/hooks")"
grep -sE '^(HOOKS|MODULES|BINARIES|FILES)=' /etc/mkinitcpio.conf
cp=$(cat /proc/sys/kernel/core_pattern 2>/dev/null)
case $cp in "|"*systemd-coredump*|"|"*apport*|"|"*abrt*) ;; "|"*) finding MED startup "Crashes are piped to an unusual program" "$cp" ;; esac
ls /proc/sys/fs/binfmt_misc/ 2>/dev/null | grep -vE '^(register|status)$' | first 20

echo "-- Boot entries --"
have efibootmgr && [ $ROOT = 1 ] && t 10 efibootmgr 2>/dev/null | cap 30
cat /boot/loader/entries/*.conf /efi/loader/entries/*.conf 2>/dev/null | grep -E '^(title|linux|initrd|options)' | cap 30
grep -hE '^[[:space:]]*linux' /boot/grub/grub.cfg /boot/grub2/grub.cfg 2>/dev/null | sort -u | cap 12
ls -la /boot 2>/dev/null | cap 40

# ----------------------------------------------------------------------------------------
sec "Kernel"
# ----------------------------------------------------------------------------------------
for k in kernel.modules_disabled kernel.kptr_restrict kernel.dmesg_restrict kernel.unprivileged_bpf_disabled kernel.yama.ptrace_scope net.ipv4.ip_forward; do
  f=/proc/sys/${k//./\/}; [ -r "$f" ] && echo "$k = $(cat "$f")"
done
[ "$(cat /proc/sys/net/ipv4/ip_forward 2>/dev/null)" = 1 ] && finding INFO network "This box forwards traffic between networks" "Normal with containers, virtual machines or a VPN; odd otherwise."
awk '{print $1}' /proc/modules 2>/dev/null | sort > "$T/mods.proc"
for m in /sys/module/*; do [ -e "$m/initstate" ] && echo "${m##*/}"; done | sort > "$T/mods.sys"
echo "modules loaded: $(count "$T/mods.proc")"
if [ -s "$T/mods.proc" ] && [ -s "$T/mods.sys" ]; then
  comm -3 "$T/mods.proc" "$T/mods.sys" | tr -d '\t' > "$T/mods.diff"
  [ -s "$T/mods.diff" ] && finding HIGH kernel "Kernel module shows in one list but not the other" "A module hiding itself looks like this: $(first 6 < "$T/mods.diff")"
fi
if have modinfo && [ -d "/usr/lib/modules/$(uname -r)" -o -d "/lib/modules/$(uname -r)" ] && [ -s "$T/owned" ]; then
  : > "$T/mods.nofile"
  while read -r m; do
    p=$(modinfo -n "$m" 2>/dev/null)
    if [ -z "$p" ]; then echo "$m" >> "$T/mods.nofile"; else echo "$p"; fi
  done < "$T/mods.proc" | unowned > "$T/mods.unowned"
  grep -E '/(updates|extramodules|dkms)/' "$T/mods.unowned" > "$T/mods.dkms"
  grep -vE '/(updates|extramodules|dkms)/' "$T/mods.unowned" > "$T/mods.odd"
  [ -s "$T/mods.dkms" ] && finding INFO kernel "$(count "$T/mods.dkms") loaded module(s) were built on this box (DKMS)" "$(sed 's#.*/##' "$T/mods.dkms" | first 10)"
  [ -s "$T/mods.odd" ] && finding MED kernel "Loaded kernel module(s) no package owns" "$(first 6 < "$T/mods.odd")"
  [ -s "$T/mods.nofile" ] && finding MED kernel "Loaded kernel module(s) with no file on disk" "$(first 8 < "$T/mods.nofile")"
fi
for m in /sys/module/*/taint; do
  v=$(cat "$m" 2>/dev/null); [ -n "$v" ] && echo "module $(basename "$(dirname "$m")") taint=$v"
done | cap 40
if [ $ROOT = 1 ]; then
  k=$(grep -c . /sys/kernel/debug/kprobes/list 2>/dev/null || true)
  [ "${k:-0}" -gt 0 ] 2>/dev/null && finding MED kernel "$k kernel probe(s) are attached" "Tracing tools do this; so do some rootkits. $(first 4 < /sys/kernel/debug/kprobes/list)"
  have bpftool && { echo "-- eBPF programs --"; t 15 bpftool prog show 2>/dev/null | grep -E '^[0-9]+:' | cap 60; }
fi

# ----------------------------------------------------------------------------------------
sec "Processes"
# ----------------------------------------------------------------------------------------
ps -eo pid,ppid,user,etimes,args --sort=pid 2>/dev/null | cut -c1-220 | cap 500
: > "$T/exes"; : > "$T/deleted"; : > "$T/preload"
for p in /proc/[0-9]*; do
  pid=${p#/proc/}
  exe=$(readlink "$p/exe" 2>/dev/null) || continue
  cmd=$(tr '\0' ' ' < "$p/cmdline" 2>/dev/null | cut -c1-200)
  case $exe in
    /memfd:*runc*) ;;
    /memfd:*) finding HIGH processes "Process $pid runs from memory with no file behind it" "$exe  $cmd" ;;
    *" (deleted)")
      case $exe in
        /tmp/*|/dev/shm/*|/var/tmp/*|/run/user/*) finding HIGH processes "Process $pid runs a deleted program from a temp folder" "$exe  $cmd" ;;
        *) echo "$pid $exe" >> "$T/deleted" ;;
      esac ;;
    /tmp/.mount_*) ;;
    /tmp/*|/dev/shm/*|/var/tmp/*) finding HIGH processes "Process $pid runs from a temp folder" "$exe  $cmd" ;;
    /home/*|/root/*)
      case $exe in */.*) finding INFO processes "Process $pid runs from a hidden folder in a home" "$exe" ;; esac ;;
    /var/lib/flatpak/*|/var/lib/docker/*|/var/lib/containers/*|/snap/*|/app/*|/nix/*) ;;
    *) echo "$exe" >> "$T/exes" ;;
  esac
  case $cmd in "["*) finding HIGH processes "Process $pid is named like a kernel thread but is a program" "$exe  $cmd" ;; esac
  case ${exe##*/} in
    bash|sh|dash|zsh|ksh|fish|python*|perl|ruby|nc|ncat|socat)
      i=$(readlink "$p/fd/0" 2>/dev/null); o=$(readlink "$p/fd/1" 2>/dev/null)
      case "$i$o" in socket:*socket:*) [ "$i" = "$o" ] && finding HIGH processes "Process $pid is a shell wired to a network socket" "$exe  $cmd" ;; esac ;;
  esac
  if [ -r "$p/environ" ]; then
    pl=$(tr '\0' '\n' < "$p/environ" 2>/dev/null | grep -m1 -E '^LD_(PRELOAD|AUDIT)=.')
    [ -n "$pl" ] && echo "$pid ${exe##*/} $pl" >> "$T/preload"
  fi
done
if [ -s "$T/owned" ] && [ $ROOT = 1 ]; then
  sort -u "$T/exes" | unowned > "$T/exes.unowned"
  [ -s "$T/exes.unowned" ] && finding MED processes "Running program(s) no package owns" "$(first 8 < "$T/exes.unowned")"
fi
[ -s "$T/deleted" ] && finding MED processes "$(count "$T/deleted") process(es) run a program file that is gone from disk" "Normal after an update with no restart; also how a program hides. $(first 5 < "$T/deleted")"
[ -s "$T/preload" ] && finding MED processes "$(count "$T/preload") process(es) have a library injected" "Steam and game tools do this. $(first 4 < "$T/preload")"
ps -eo pid,args 2>/dev/null | grep -Ei 'xmrig|minerd|kdevtmpfsi|kinsing|cpuminer|stratum\+tcp|cryptonight|nicehash' | grep -v 'grep -Ei' > "$T/miner"
[ -s "$T/miner" ] && finding HIGH processes "Coin miner running" "$(first 3 < "$T/miner")"

echo "-- Looking for processes hidden from the process list --"
max=$(cat /proc/sys/kernel/pid_max 2>/dev/null || echo 32768); [ "$max" -gt 4194304 ] && max=4194304
declare -A seen=()
for p in /proc/[0-9]*; do seen[${p#/proc/}]=1; done
hidden=0
for ((i = 1; i <= max; i++)); do
  [[ -d /proc/$i ]] || continue
  [[ -n ${seen[$i]:-} ]] && continue
  tg=$(awk '/^Tgid:/{print $2; exit}' "/proc/$i/status" 2>/dev/null)
  [ "$tg" = "$i" ] || continue
  ls /proc 2>/dev/null | grep -qx "$i" && continue
  [[ -d /proc/$i ]] || continue
  hidden=$((hidden + 1))
  finding HIGH processes "Process $i exists but is hidden from the process list" "$(tr '\0' ' ' < "/proc/$i/cmdline" 2>/dev/null | cut -c1-160) exe=$(readlink "/proc/$i/exe" 2>/dev/null)"
done
echo "checked $max process numbers, hidden: $hidden"

# ----------------------------------------------------------------------------------------
sec "Network"
# ----------------------------------------------------------------------------------------
ip -br addr 2>/dev/null; ip route 2>/dev/null; ip -6 route 2>/dev/null | cap 20
echo "-- DNS --"
grep -vE '^[[:space:]]*(#|$)' /etc/resolv.conf 2>/dev/null
have resolvectl && t 10 resolvectl dns 2>/dev/null | cap 20
echo "-- Hosts file --"
grep -vE '^[[:space:]]*(#|$)' /etc/hosts 2>/dev/null | grep -vE '^(127\.|::1|ff0[02]::|fe00::)' > "$T/hosts"; cap 40 < "$T/hosts"
[ -s "$T/hosts" ] && finding INFO network "$(count "$T/hosts") name(s) are pinned in the hosts file" "$(first 5 < "$T/hosts")"
ip -d link 2>/dev/null | awk '/^[0-9]+:/{ifc=$2; sub(/[:@].*/, "", ifc); if ($3 ~ /PROMISC/) print ifc} /promiscuity [1-9]/{print ifc}' | sort -u > "$T/promisc"
[ -s "$T/promisc" ] && finding MED network "Network card is listening to all traffic, not only its own" "Bridges for containers and virtual machines do this; so does a packet sniffer. $(first 6 < "$T/promisc")"
if have ss; then
  echo "-- Listening --"
  ss -Htulnp 2>/dev/null | tee "$T/listen" | cap 100
  awk '{ a=$5; sub(/:[^:]*$/, "", a); if (a !~ /^(127\.|\[::1\]|\[::ffff:127\.)/ && a !~ /%lo$/) { p=$5; sub(/.*:/, "", p); proc=$0; if (match(proc, /users:\(\("[^"]*"/)) proc=substr(proc, RSTART+9, RLENGTH-10); else proc="?"; print $1"/"p" "proc } }' "$T/listen" | sort -u > "$T/open"
  [ -s "$T/open" ] && finding INFO network "$(count "$T/open") port(s) open to other machines" "$(first 20 < "$T/open")"
  echo "-- Connections --"
  ss -Htnp state established 2>/dev/null | cap 120
  [ $ROOT = 1 ] && { echo "-- Raw packet sockets --"; ss -Hlnp0 2>/dev/null | cap 30; }
fi
echo "-- Firewall --"
fw=0
have nft && [ $ROOT = 1 ] && { r=$(t 15 nft list ruleset 2>/dev/null | grep -c .); echo "nftables lines: $r"; [ "$r" -gt 0 ] && fw=1; }
have iptables-save && [ $ROOT = 1 ] && { r=$(t 15 iptables-save 2>/dev/null | grep -c '^-A'); echo "iptables rules: $r"; [ "$r" -gt 0 ] && fw=1; }
have firewall-cmd && echo "firewalld: $(t 10 firewall-cmd --state 2>&1)"
have ufw && [ $ROOT = 1 ] && t 10 ufw status 2>/dev/null | head -n 3
[ $ROOT = 1 ] && [ $fw = 0 ] && finding MED network "No firewall rules are loaded" "Every open port above can be reached by anything on the network."
have wg && [ $ROOT = 1 ] && [ -n "$(wg show interfaces 2>/dev/null)" ] && finding INFO network "WireGuard tunnel(s) up" "$(wg show interfaces 2>/dev/null)"
ls /etc/NetworkManager/system-connections/ 2>/dev/null | cap 30
env | grep -iE '^(https?|all|ftp)_proxy=' > "$T/proxy"; grep -shiE '^[^#]*(https?|all)_proxy=' /etc/environment /etc/profile.d/* >> "$T/proxy" 2>/dev/null
[ -s "$T/proxy" ] && finding MED network "Traffic is sent through a proxy" "$(first 3 < "$T/proxy")"

# ----------------------------------------------------------------------------------------
sec "Files"
# ----------------------------------------------------------------------------------------
ROOTS=()
if have findmnt; then
  while read -r tgt fs; do
    case $fs in ext2|ext3|ext4|btrfs|xfs|f2fs|jfs|zfs|bcachefs|reiserfs) ;; *) continue ;; esac
    case $tgt in /mnt|/mnt/*|/media|/media/*|/run/*|/var/lib/docker/*|/.snapshots*|/timeshift*) continue ;; esac
    ROOTS+=("$tgt")
  done < <(findmnt -rno TARGET,FSTYPE 2>/dev/null)
fi
[ ${#ROOTS[@]} -eq 0 ] && ROOTS=(/)
echo "walking: ${ROOTS[*]}  (drives under /mnt, /media and /run/media are left out)"
if [ $ROOT = 1 ]; then
  t 3600 find "${ROOTS[@]}" -xdev \( -path /proc -o -path /sys -o -path /dev -o -path /run -o -path /var/lib/docker -o -path /var/lib/containers -o -path /var/lib/flatpak -o -path '/.snapshots' -o -path /timeshift \) -prune -o \( \
      \( -type f -perm /6000 -printf 'S\t%m\t%u:%g\t%p\n' \) , \
      \( \( -nouser -o -nogroup \) -printf 'N\t%m\t%U:%G\t%p\n' \) , \
      \( -type f -perm -0002 -printf 'W\t%m\t%u:%g\t%p\n' \) , \
      \( \( -name '...' -o -name '.. ' -o -name '. ' -o -name ' ' -o -name '..  ' \) -printf 'D\t%m\t%u:%g\t%p\n' \) \
    \) 2>/dev/null > "$T/walk"
  awk -F'\t' '$1=="S"{print $4}' "$T/walk" | sort -u > "$T/suid"
  echo "-- Programs that run with their owner's rights (setuid/setgid): $(count "$T/suid") --"
  awk -F'\t' '$1=="S"{print $2, $3, $4}' "$T/walk" | cap 120
  grep -E '^/(home|root|tmp|var/tmp)/' "$T/suid" > "$T/suid.bad"
  if [ -s "$T/owned" ]; then unowned < "$T/suid" >> "$T/suid.bad"; fi
  if [ -s "$T/suid.expected" ]; then norm < "$T/suid" | sort -u | comm -23 - "$T/suid.expected" >> "$T/suid.bad"
  else grep -E '/(bash|sh|dash|zsh|ksh|fish|python[0-9.]*|perl|ruby|node|php|find|vim?|nano|less|more|awk|gawk|sed|tar|cp|mv|env|nmap|gdb|strace|socat|nc|ncat|tcpdump|tee|dd|cat|xxd|busybox|rsync|curl|wget|make|docker)$' "$T/suid" >> "$T/suid.bad"; fi
  sort -u "$T/suid.bad" | head -n 30 | while read -r f; do
    finding HIGH files "Unexpected program with root's rights: $f" "$(ls -l "$f" 2>/dev/null). No package installs it this way; a copy of a shell left like this is a back door."
  done
  awk -F'\t' '$1=="D"{print $4}' "$T/walk" > "$T/oddnames"
  [ -s "$T/oddnames" ] && finding HIGH files "Folder or file named to look like nothing" "$(sed 's/.*/"&"/' "$T/oddnames" | first 6)"
  awk -F'\t' '$1=="W" && $4 !~ "^/(home|var/tmp|var/crash|var/lib/systemd/coredump)/" {print $4}' "$T/walk" > "$T/ww"
  [ -s "$T/ww" ] && finding MED files "$(count "$T/ww") system file(s) any account can change" "$(first 6 < "$T/ww")"
  awk -F'\t' '$1=="N"{print $4}' "$T/walk" > "$T/noowner"
  grep -E '^/(usr|etc|boot|opt)/' "$T/noowner" > "$T/noowner.sys"
  [ -s "$T/noowner.sys" ] && finding MED files "$(count "$T/noowner.sys") system file(s) belong to an account that does not exist" "$(first 6 < "$T/noowner.sys")"
  n=$(count "$T/noowner"); [ "$n" -gt 0 ] && finding INFO files "$n file(s) belong to an account that does not exist" "Left by a deleted account or copied from another machine. $(first 4 < "$T/noowner")"
fi
find /dev -xdev -type f 2>/dev/null > "$T/devfiles"
[ -s "$T/devfiles" ] && finding MED files "Ordinary file(s) hiding among the device files in /dev" "$(first 5 < "$T/devfiles")"
find /tmp /var/tmp /dev/shm -xdev -maxdepth 3 \( -name '.X*' -o -name '.ICE-unix' -o -name '.XIM-unix' -o -name '.font-unix' -o -name '.Test-unix' -o -name '.mount_*' -o -name 'systemd-private-*' -o -path "$T" \) -prune -o \
  \( \( -type f -perm /111 \) -o -name '.*' \) -print 2>/dev/null > "$T/tmpodd"
[ -s "$T/tmpodd" ] && finding MED files "$(count "$T/tmpodd") hidden item(s) or program(s) in temp folders" "$(first 8 < "$T/tmpodd")"
if have lsattr && [ $ROOT = 1 ]; then
  t 120 lsattr -R /etc /usr/bin /root /boot 2>/dev/null | awk 'NF==2 && $1 ~ /^[-A-Za-z]+$/ && $1 ~ /[ia]/ {print $2" ["$1"]"}' > "$T/immutable"
  [ -s "$T/immutable" ] && finding MED files "$(count "$T/immutable") file(s) are locked against change or deletion" "Malware does this to survive removal. $(first 5 < "$T/immutable")"
fi
if have getcap && [ $ROOT = 1 ]; then
  echo "-- Programs given single root powers (capabilities) --"
  t 300 getcap -r /usr /opt /etc /root 2>/dev/null | tee "$T/caps" | cap 60
  if [ -s "$T/owned" ]; then
    awk '{print $1}' "$T/caps" | unowned > "$T/caps.unowned"
    [ -s "$T/caps.unowned" ] && finding HIGH files "Program no package owns holds root powers" "$(grep -F -f "$T/caps.unowned" "$T/caps" | first 5)"
  fi
  grep -E 'cap_(setuid|setgid|sys_admin|sys_module|sys_ptrace|dac_override|dac_read_search)|=ep$' "$T/caps" | grep -E '/(bash|sh|dash|zsh|python[0-9.]*|perl|ruby|node|php|gdb|vim?|tar|find|env|awk|gawk)[ =]' > "$T/caps.interp"
  [ -s "$T/caps.interp" ] && finding HIGH files "A scripting program holds root powers" "$(first 4 < "$T/caps.interp")"
fi
echo "-- Settings changed in the last $DAYS days --"
find /etc -xdev -type f -mtime "-$DAYS" -printf '%TY-%Tm-%Td %TH:%TM  %p\n' 2>/dev/null | sort -r | cap 60

# ----------------------------------------------------------------------------------------
if [ $DEEP = 1 ]; then
sec "Other scanners"
# ----------------------------------------------------------------------------------------
  if [ $INSTALL = 1 ] && [ $ROOT = 1 ]; then
    echo "installing scanners (this changes the system)"
    case $FAMILY in
      arch) t 900 pacman -S --needed --noconfirm rkhunter lynis clamav 2>&1 | tail -n 5 ;;
      debian) DEBIAN_FRONTEND=noninteractive t 900 apt-get install -y rkhunter chkrootkit lynis clamav 2>&1 | tail -n 5 ;;
    esac
    have freshclam && { have systemctl && systemctl stop clamav-freshclam 2>/dev/null; t 600 freshclam 2>&1 | tail -n 3; }
  fi
  missing=""
  for tool in rkhunter chkrootkit lynis clamscan; do have "$tool" || missing+="$tool "; done
  [ -n "$missing" ] && echo "not installed, skipped: $missing"
  if have rkhunter && [ $ROOT = 1 ]; then
    echo "-- rkhunter --"
    t 1200 rkhunter --check --skip-keypress --report-warnings-only --nocolors --no-mail-on-warning 2>&1 | tee "$T/rkh" | cap 150
    n=$(grep -c 'Warning' "$T/rkh"); [ "$n" -gt 0 ] && finding MED scanners "rkhunter gave $n warning(s)" "$(grep 'Warning' "$T/rkh" | first 5)"
  fi
  if have chkrootkit && [ $ROOT = 1 ]; then
    echo "-- chkrootkit --"
    t 900 chkrootkit -q 2>&1 | tee "$T/chk" | cap 100
    [ -s "$T/chk" ] && finding MED scanners "chkrootkit flagged $(count "$T/chk") line(s)" "$(first 5 < "$T/chk")"
  fi
  if have lynis && [ $ROOT = 1 ]; then
    echo "-- lynis --"
    t 1200 lynis audit system --quick --no-colors --quiet >/dev/null 2>&1
    grep -E '^(warning|hardening_index)' /var/log/lynis-report.dat 2>/dev/null | tee "$T/lynis" | cap 60
    n=$(grep -c '^warning' "$T/lynis" 2>/dev/null || true); [ "${n:-0}" -gt 0 ] && finding MED scanners "lynis gave $n warning(s)" "$(grep '^warning' "$T/lynis" | sed 's/^warning\[\]=//' | first 5)"
  fi
  if have clamscan; then
    echo "-- ClamAV --"
    if ls /var/lib/clamav/*.c[vl]d >/dev/null 2>&1; then
      targets=()
      for d in /home /root /tmp /var/tmp /opt /usr/local /srv; do [ -d "$d" ] && targets+=("$d"); done
      t 7200 clamscan -r -i --no-summary "${targets[@]}" 2>/dev/null | tee "$T/clam" | cap 100
      grep ' FOUND$' "$T/clam" | head -n 20 | while read -r l; do finding HIGH scanners "ClamAV: $l" ""; done
    else
      echo "no virus definitions; run freshclam first"
    fi
  fi
fi

# ----------------------------------------------------------------------------------------
[ "$TSV" = 1 ] && exec 1>&3
h=$(grep -c '^HIGH' "$T/findings" || true); m=$(grep -c '^MED' "$T/findings" || true); i=$(grep -c '^INFO' "$T/findings" || true)
if [ "$TSV" = 1 ]; then
  printf 'severity\tarea\tfinding\tdetail\n'
  for s in HIGH MED INFO; do grep "^$s" "$T/findings"; done
else
  sec "Findings: $h high, $m medium, $i info"
  for s in HIGH MED INFO; do
    grep "^$s" "$T/findings" | awk -F'\t' '{printf "%-4s  %-9s  %s\n", $1, $2, $3; if ($4!="") printf "                 %s\n", $4}'
  done
  echo
  echo "A rootkit in the running kernel can hide from every check above. Nothing found here"
  echo "means nothing ordinary found. To be certain, scan the disk from other boot media."
fi
[ "$h" -gt 0 ] && return 2
[ "$m" -gt 0 ] && return 1
return 0
}

main "$@" </dev/null
