# Text ending in "|" or "| MODEL" (a model name in agent-models.toml) is sent to `agent run`
# instead of to zsh, as the personal identity in a directory that agent-models.toml gives to no
# identity. A trailing "|" is incomplete shell syntax, but "| MODEL" shadows a real
# pipeline into a command with that name.
# Ctrl-X Ctrl-A replaces the prompt's text with a command suggested by `agent suggest-command`. The
# text is recorded in atuin history; undo (Ctrl-_) also restores it. Tab directly after a trailing
# "|" does the same with the text before the "|"; this shadows completing a command name after a
# pipe with no space.

agent-text-command() {
    [[ $1 =~ '^(.*[^|[:space:]])[[:space:]]*\|[[:space:]]*([[:alnum:]_.-]*)[[:space:]]*$' ]] || return 0
    local text=$match[1] model=$match[2]
    [[ -z $model ]] || (( ${${(f)"$(agent-model-names)"}[(Ie)$model]} )) || return 0
    print -r -- "agent run --default-identity personal${model:+ -m $model} <<< ${(qq)text}"
}

agent-model-names() {
    local line
    for line in "${(@f)$(<${AGENT_MODELS:-~/.config/agent-models.toml})}"; do
        [[ $line =~ '^name = "(.*)"$' ]] && print -r -- $match[1]
    done
}

agent-accept-line() {
    local cmd=$(agent-text-command "$BUFFER")
    [[ -n $cmd ]] && BUFFER=$cmd
    zle accept-line
}

agent-suggest-command-widget() {
    local text=${1:-$BUFFER}
    [[ -n $text ]] || return
    local pick=$(agent pick -w --anywhere)  # suggest-command runs on -w
    zle reset-prompt
    local model=$(jq -r '.name // empty' <<<$pick) effort=$(jq -r '.effort // empty' <<<$pick)
    [[ -n $model ]] || return
    zle -M "asking $model${effort:+ ($effort)}..."
    zle -R
    local cmd err=$(mktemp)
    if cmd=$(print -r -- "$text" | AGENT_MODEL=$model AGENT_EFFORT=$effort agent suggest-command 2>$err); then
        agent-record-history "$text"
        BUFFER=$cmd
        CURSOR=$#BUFFER
        zle -M ""
    else
        zle -M "$(<$err)"
    fi
    rm -f $err
}
agent-tab-widget() {
    if [[ -z $RBUFFER && $LBUFFER =~ '^(.*[^|[:space:]])[[:space:]]*\|$' ]]; then
        agent-suggest-command-widget "$match[1]"
    else
        zle expand-or-complete
    fi
}
agent-record-history() {
    atuin history end --exit 0 "$(atuin history start -- "$1")"
}

zle -N agent-accept-line
zle -N agent-suggest-command-widget
zle -N agent-tab-widget
bindkey '^M' agent-accept-line
bindkey '^x^a' agent-suggest-command-widget
bindkey '^I' agent-tab-widget
