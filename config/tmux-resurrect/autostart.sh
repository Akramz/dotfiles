#!/usr/bin/env bash

sleep 1
[ "$(tmux display -p '#{b:socket_path}')" = default ] || exit 0

status="$(tmux show -gqv status-right)"
[[ $status == *continuum_save.sh* ]] \
  || tmux set -g status-right "#($HOME/.tmux/plugins/tmux-continuum/scripts/continuum_save.sh)$status"
tmux set -g @continuum-save-last-timestamp "$(date +%s)"

[ $(( $(date +%s) - $(tmux display -p '#{start_time}') )) -lt 10 ] || exit 0
"$HOME/.tmux/plugins/tmux-resurrect/scripts/restore.sh"
