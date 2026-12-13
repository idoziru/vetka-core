#!/usr/bin/env bash
# Воспроизвести образ защищённой машины vetka из исходников (LOG-26 этап 13) и напечатать его digest.
#
#   scripts/reproduce-image.sh <коммит vetka-core> [адрес репозитория]
#
# Сборка та же, что в .github/workflows/image.yml: linux/amd64, SOURCE_DATE_EPOCH = время коммита, без provenance
# и SBOM в манифесте, rewrite-timestamp. Совпал digest с тем, что отдаёт /attestation машины (и с публичной сборкой
# в ghcr.io/idoziru/vetka-core), — значит, машина запускает ровно этот код. Нужны git, docker с buildx и python3;
# для вывода OCI нужен builder с драйвером docker-container (`docker buildx create --use` один раз).
set -euo pipefail

if [ $# -lt 1 ] || [ $# -gt 2 ]; then
  echo "использование: $0 <коммит> [адрес репозитория]" >&2
  exit 2
fi
commit=$1
repo=${2:-https://github.com/idoziru/vetka-core.git}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

git clone -q "$repo" "$work/src"
git -C "$work/src" checkout -q "$commit"
epoch=$(git -C "$work/src" log -1 --format=%ct)

SOURCE_DATE_EPOCH=$epoch docker buildx build --platform linux/amd64 --provenance=false --sbom=false --no-cache \
  --build-arg SOURCE_DATE_EPOCH="$epoch" \
  --output "type=oci,dest=$work/image.tar,oci-mediatypes=true,compression=gzip,rewrite-timestamp=true" \
  --metadata-file "$work/meta.json" "$work/src" >&2
python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["containerimage.digest"])' "$work/meta.json"
