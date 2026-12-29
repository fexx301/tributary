#!/usr/bin/env bash
# prove.sh WHAT COMMAND: runs one of the tests, and says in plain words what it was for and what came out. On GitHub that is shown on the
# page of the run.
set -uo pipefail
cd "$(dirname "$0")"
what=$1
shift
out=$(mktemp)
"$@" 2>&1 | tee "$out"
rc=${PIPESTATUS[0]}
right=$(grep -c '^ok' "$out")
wrong=$(grep -cE '^(FAIL|WRONG)' "$out")
case $what in
  machines) say="A whole machine was copied by virtax in the middle of a parallel loop. The copies shared the work, and their memory was merged into the one program that went on. Each of these gave what it gives alone, byte for byte; the last one was killed in the middle, and its copies cleared themselves away." ;;
  merge) say="Programs that write in every way we could think of, with 1, 2, 3 and 7 copies and 1 and 4 threads. Processes stand in for machines here." ;;
  holes) say="Programs written to get a wrong answer out of it without a word. The first version got most of the first 24 wrong. Now each is right, or stays where it was." ;;
  chance) say="Programs that nobody has seen before: they were made by chance for this run, in C and C++, of loops that allocate, sort, throw, lock and add up. Each prints on 2, 3 and 5 copies what it prints alone." ;;
  lost) say="Copies that are killed, frozen, or come back when another has their work already." ;;
  others) say="Twelve programs that others wrote, unchanged, with every loop forced to be shared out, however short. The list was written down before they were run: docs/others.md." ;;
esac
[ "$rc" = 0 ] && [ "$right" -gt 0 ] && [ "$wrong" = 0 ] && verdict="PROVEN: $right of $right right" || {
  verdict="NOT PROVEN: $right right, $wrong wrong, and it ended with $rc"
  say="What this should have shown, and did not: $say"
}
{
  echo "### $verdict"
  echo
  echo "$say"
  echo
  echo '```'
  grep -E '^(ok|FAIL|WRONG)' "$out" | cut -c1-200 | head -"${LINES_SHOWN:-30}"
  [ "$right" -gt "${LINES_SHOWN:-30}" ] && echo "... and $((right - ${LINES_SHOWN:-30})) more"
  echo '```'
} | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
# GitHub shows the text above and the log only to who is signed in, and a notice to everybody
[ -z "${GITHUB_ACTIONS:-}" ] || echo "::$([ "${verdict%%:*}" = PROVEN ] && echo notice || echo error) title=$verdict::$say"
[ "${verdict%%:*}" = PROVEN ]
