# LocezOS out-of-the-box interactive shell defaults
# Set LOCEZOS_NO_SHELL_INIT=1 in your environment to opt out.
if status is-interactive; and not set -q LOCEZOS_NO_SHELL_INIT
    set -g fish_greeting ""

    if not set -q EDITOR
        if type -q hx
            set -gx EDITOR hx
        else if type -q vim
            set -gx EDITOR vim
        end
    end

    if type -q starship
        starship init fish | source
    end

    if type -q zoxide
        zoxide init fish | source
    end

    if type -q atuin
        atuin init fish | source
    end
end
