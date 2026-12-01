#!/usr/bin/env bash
# Для сценария исходной V018 одобрены только эти два точных minor-релиза.
# Допускается один скобочный суффикс упаковщика, например Debian.
pg_legacy_version_is() {
  local text=${1-} wanted=${2-}
  local pattern='^postgres \(PostgreSQL\) (15\.13|17\.11)( \([^()]+\))?$'
  case $wanted in 15.13|17.11) ;; *) return 1 ;; esac
  [[ $text =~ $pattern && ${BASH_REMATCH[1]} == "$wanted" ]]
}

pg_legacy_version_supported() {
  pg_legacy_version_is "${1-}" 15.13 || pg_legacy_version_is "${1-}" 17.11
}
