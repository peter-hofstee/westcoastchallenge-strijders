#!/bin/sh
set -eu

revision="${1:?Pass the approved 40-character Git commit revision}"
password_hash="${2:?Pass the 64-character SHA-256 login password hash}"
config="${3:-/config}"
case "$revision" in *[!a-f0-9]*|"") echo "Invalid revision" >&2; exit 1;; esac
case "$password_hash" in *[!a-f0-9]*|"") echo "Invalid password hash" >&2; exit 1;; esac
[ "${#revision}" = 40 ] && [ "${#password_hash}" = 64 ] || { echo "Invalid argument length" >&2; exit 1; }
for file in configuration.yaml wcc-location.yaml custom_components/wcc_location/__init__.py custom_components/wcc_location/position.py; do
  [ -f "$config/$file" ] || { echo "Existing WCC installation not found: $config/$file" >&2; exit 1; }
done

umask 077
stage="$(mktemp -d "$config/wcc-update-XXXXXX")"
base="https://raw.githubusercontent.com/peter-hofstee/westcoastchallenge-strijders/$revision/home-assistant/custom_components/wcc_location"
for file in __init__.py position.py; do
  curl --fail --silent --show-error "$base/$file" -o "$stage/$file"
done
sed '/^login_password_hash:/d' "$config/wcc-location.yaml" > "$stage/wcc-location.yaml"
printf '\nlogin_password_hash: %s\n' "$password_hash" >> "$stage/wcc-location.yaml"
backup="$(mktemp -d "$config/wcc-backup-XXXXXX")"
for file in __init__.py position.py; do
  cp "$config/custom_components/wcc_location/$file" "$backup/$file"
done
cp "$config/wcc-location.yaml" "$backup/wcc-location.yaml"
restore_needed=1
restore_on_failure() {
  if [ "$restore_needed" = 1 ]; then
    for file in __init__.py position.py; do
      cp "$backup/$file" "$config/custom_components/wcc_location/$file"
    done
    cp "$backup/wcc-location.yaml" "$config/wcc-location.yaml"
    echo "Update failed. Previous files restored. Backup: $backup" >&2
  fi
}
trap restore_on_failure EXIT
for file in __init__.py position.py; do
  mv "$stage/$file" "$config/custom_components/wcc_location/$file"
done
mv "$stage/wcc-location.yaml" "$config/wcc-location.yaml"
rmdir "$stage"
if ! ha core check; then
  exit 1
fi
restore_needed=0
trap - EXIT
echo "WCC updated and configuration checked. Backup: $backup"
echo "Restart Home Assistant Core to activate persistent 14-day login and simulation protection."
