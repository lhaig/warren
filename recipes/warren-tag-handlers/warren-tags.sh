# Shared by Warren's tag handlers, which source it: the file names a handler
# reads from standard input, checked, and reduced to those systemd would find a
# file for.  Shell builtins only: a root being installed holds little else.

status=0    # becomes 1 for anything that must fail the handler
names=()

say() { printf '%s: %s\n' "${0##*/}" "$*"; }

# read_names DIR SUFFIX: set names to the base names of the paths on standard
# input that are a file named *SUFFIX directly in DIR; report every other path
read_names() {
    local dir=$1 suffix=$2 path name
    names=()
    while IFS= read -r path || [ -n "$path" ]; do
        name=${path#"$dir"/}
        if [[ $path != "$dir"/*"$suffix" || $name == */* || $name == -* ||
              $name == "$suffix" || $name == *[[:cntrl:]]* ]]; then
            # %q: a control character must not reach the terminal
            printf '%s: rejected, not a %s file in %s: %q\n' \
                "${0##*/}" "$suffix" "$dir" "$path" >&2
            status=1
            continue
        fi
        names+=("$name")
    done
}

# keep_effective KIND: drop the names that no systemd directory KIND holds, and
# the masked ones.  A bare name makes the systemd tools read the file of the
# directory with the highest priority, so an administrator's file wins.  A mask
# is a link to /dev/null.  In a root without /dev it dangles, and the tools then
# read the package's file, so the mask is honoured here: a link to a character
# device or to nothing.
keep_effective() {
    local kind=$1 name dir found kept=()
    for name in "${names[@]}"; do
        found=
        for dir in /etc /run /usr/local/lib /usr/lib; do
            if [ -e "$dir/$kind/$name" ] || [ -L "$dir/$kind/$name" ]; then
                found=$dir/$kind/$name
                break
            fi
        done
        if [ -z "$found" ]; then
            say "skipping $name: no $kind directory has it"
        elif [ ! -e "$found" ] || [ -c "$found" ]; then
            say "skipping $name: $found is a mask or a dangling link"
        else
            kept+=("$name")
        fi
    done
    names=("${kept[@]}")
}
