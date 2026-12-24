# Shared by Warren's tag handlers, which source it: the file names a handler
# reads from standard input, checked, and reduced to those systemd would find a
# file for.  Shell builtins only, as this file needs nothing more; 30-units
# uses a few coreutils programs, which the package requires.

status=0    # becomes 1 for anything that must fail the handler
names=()

say() { printf '%s: %s\n' "${0##*/}" "$*"; }

# reject WHY TEXT: report input that no handler acts on, and fail the handler
reject() {
    # %q: a control character must not reach the terminal
    printf '%s: rejected, %s: %q\n' "${0##*/}" "$1" "$2" >&2
    status=1
}

# direct_name DIR SUFFIX PATH: set name to the base name of PATH and succeed
# when PATH is a file named *SUFFIX directly in DIR
direct_name() {
    local dir=$1 suffix=$2 path=$3
    name=${path#"$dir"/}
    [[ $path == "$dir"/*"$suffix" && $name != */* && $name != -* &&
       $name != "$suffix" && $name != *[[:cntrl:]]* ]]
}

# read_names DIR SUFFIX: set names to the base names of the paths on standard
# input that are a file named *SUFFIX directly in DIR; report every other path
read_names() {
    local dir=$1 suffix=$2 path name
    names=()
    while IFS= read -r path || [ -n "$path" ]; do
        if direct_name "$dir" "$suffix" "$path"; then
            names+=("$name")
        else
            reject "not a $suffix file in $dir" "$path"
        fi
    done
}

# read_pairs: the input of a "datasource multitag" handler, a line of tags and
# then the path.  Sets paths and, at the same index, tagged_as.  A line starting
# with "/" is a path, so a line without its partner is reported and the pairs
# after it are read as they are.
read_pairs() {
    local line tags=
    paths=() tagged_as=()
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ $line != /* ]]; then
            [ -z "$tags" ] || reject "tags without a path" "$tags"
            tags=$line
        elif [ -n "$tags" ]; then
            paths+=("$line")
            tagged_as+=("$tags")
            tags=
        else
            reject "a path without its tags" "$line"
        fi
    done
    [ -z "$tags" ] || reject "tags without a path" "$tags"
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
