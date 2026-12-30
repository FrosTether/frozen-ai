#!/usr/bin/env bash
# Runs a build step; if it fails, the end of its log becomes a GitHub error note
# on the pull request, so a failed build says why without opening the log.
# Usage: bash packaging/ci-run.sh "Title" command args...
title="$1"; shift
log="$(mktemp)"
"$@" >"$log" 2>&1
rc=$?
cat "$log"
if [ "$rc" -ne 0 ]; then
  msg="$(tail -n 60 "$log" | tail -c 6000 | sed -e 's/%/%25/g' -e 's/\r/%0D/g' | awk 'BEGIN{ORS="%0A"}{print}')"
  echo "::error title=${title}::${msg}"
fi
exit "$rc"
