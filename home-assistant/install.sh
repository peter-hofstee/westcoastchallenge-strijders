#!/bin/sh
set -eu

revision="${1:?Pass the approved 40-character Git commit revision}"
case "$revision" in *[!a-f0-9]*|"") echo "Invalid revision" >&2; exit 1;; esac
[ "${#revision}" = 40 ] || { echo "Invalid revision length" >&2; exit 1; }
config="${2:-/config}"
[ -f "$config/configuration.yaml" ] || { echo "Home Assistant config not found" >&2; exit 1; }
if [ -e "$config/custom_components/wcc_location" ] || [ -e "$config/wcc-location.yaml" ] ||
   grep -q '^wcc_location:' "$config/configuration.yaml"; then
  echo "WCC already exists; inspect it before updating. Nothing changed." >&2
  exit 1
fi

base="https://raw.githubusercontent.com/peter-hofstee/westcoastchallenge-strijders/$revision/home-assistant/custom_components/wcc_location"
stage="$(mktemp -d "$config/wcc-install-XXXXXX")"
for file in __init__.py position.py manifest.json; do
  curl --fail --silent --show-error "$base/$file" -o "$stage/$file"
done
key="$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"
[ "${#key}" = 64 ] || { echo "Random key generation failed" >&2; exit 1; }
umask 077
printf 'write_token: %s\n' "$key" > "$stage/wcc-location.yaml"
cp "$config/configuration.yaml" "$stage/configuration.yaml.before-wcc"
cp "$config/configuration.yaml" "$stage/configuration.yaml"
printf '\nwcc_location: !include wcc-location.yaml\n' >> "$stage/configuration.yaml"
mkdir -p "$config/custom_components"
mkdir "$config/custom_components/wcc_location"
for file in __init__.py position.py manifest.json; do
  mv "$stage/$file" "$config/custom_components/wcc_location/$file"
done
mv "$stage/wcc-location.yaml" "$config/wcc-location.yaml"
mv "$stage/configuration.yaml" "$config/configuration.yaml"
echo "WCC installed. Original configuration backup: $stage/configuration.yaml.before-wcc"
echo "Check the Home Assistant configuration, then restart Core once."
echo "The private WCC write key is in $config/wcc-location.yaml; do not publish it."
