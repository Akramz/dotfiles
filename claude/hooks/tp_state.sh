#!/bin/sh
[ -n "$TMUX_PANE" ] || exit 0
state=$1
input=$(cat)
if [ "$state" = new ] && printf '%s' "$input" | grep -Eq '"(source|reason)": *"(resume|compact|reload|fork)"'; then
  exit 0
fi
s=$(tmux display -p -t "$TMUX_PANE" '#S' 2>/dev/null) || exit 0
dir=$HOME/.cache/tp
mkdir -p "$dir/state"
now=$(date +%s)
prev='' at=0
[ -f "$dir/state/$s" ] && read -r prev at < "$dir/state/$s"
if [ "$state" = running ] && { [ "$prev" = ready ] || [ "$prev" = parked ]; } && [ $((now - at)) -lt 43200 ]; then
  printf '%s\t%s\t%s\n' "$now" "$s" $((now - at)) >> "$dir/log"
fi
if [ "$state" = ready ] && tmux list-clients -t "=$s" -F '#{client_flags}' 2>/dev/null | grep -q focused; then
  state=parked
fi
printf '%s %s\n' "$state" "$now" > "$dir/state/$s"
