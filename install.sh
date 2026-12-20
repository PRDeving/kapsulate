#!/usr/bin/env bash
# Keep the entire installer in a function so a truncated download cannot start it.
install_kapsulate() (
    set -euo pipefail
    fail() { printf '%s\n' "$*" >&2; exit 1; }
    source_file=
    check_only=false
    skills=both
    mode=()
    while (($#)); do
        case "$1" in
            --local) source_file=${2:?Missing local executable}; shift 2 ;;
            --check) check_only=true; shift ;;
            --standalone) mode=(--standalone); shift ;;
            --no-skills) skills=none; shift ;;
            --skills=*) skills=${1#*=}; shift ;;
            --skills)
                skills=both
                shift
                if (( $# )) && [[ $1 != -* ]]; then skills=$1; shift; fi
                ;;
            --help|-h)
                cat <<'HELP'
Usage: bash install.sh [--check] [--standalone] [--local PATH/kapsulate] [--skills=TARGET | --no-skills]
Place kapsulated beside a local CLI binary. Skills are fetched from GitHub main on every install.
  --skills=both     Install the Kapsulate skill for both targets (default).
  --skills=agents   Install only in ~/.agents/skills/kapsulate.
  --skills=claude   Install only in ~/.claude/skills/kapsulate.
  --no-skills       Skip skill installation and leave existing copies untouched.
HELP
                exit 0 ;;
            *) fail "Unknown option $1" ;;
        esac
    done
    case "$skills" in
        both|agents|claude|none) ;;
        *) fail 'Invalid --skills target. Use both, agents, claude or none.' ;;
    esac
    [[ $(uname -s) == Linux && $(uname -m) == x86_64 ]] || fail 'Kapsulate requires Linux x86-64.'
    (( EUID != 0 )) || fail 'Run install.sh as a regular user. Only package installation uses sudo.'
    # Match the provider's search order, including distributions that keep
    # virtiofsd outside PATH. Kapsulate needs UID/GID translation for --fs.
    find_virtiofsd() {
        local candidate
        for candidate in virtiofsd /usr/libexec/virtiofsd /usr/lib/qemu/virtiofsd; do
            if command -v "$candidate" >/dev/null; then
                command -v "$candidate"
                return 0
            fi
        done
        return 1
    }
    missing_packages() {
        missing=()
        command -v qemu-system-x86_64 >/dev/null || missing+=(qemu-system-x86)
        command -v qemu-img >/dev/null || missing+=(qemu-utils)
        command -v genisoimage >/dev/null || command -v mkisofs >/dev/null || missing+=(genisoimage)
        if ! command -v ssh >/dev/null || ! command -v ssh-keygen >/dev/null; then
            missing+=(openssh-client)
        fi
        command -v cmp >/dev/null || missing+=(diffutils)
        command -v flock >/dev/null || missing+=(util-linux)
        if [[ $skills != none ]]; then
            command -v git >/dev/null || missing+=(git)
            command -v jq >/dev/null || missing+=(jq)
        fi
        if ! command -v sha256sum >/dev/null || ! command -v timeout >/dev/null; then
            missing+=(coreutils)
        fi
        [[ -n $source_file ]] || command -v wget >/dev/null || missing+=(wget)
        [[ -s /etc/ssl/certs/ca-certificates.crt || -s /etc/pki/tls/certs/ca-bundle.crt ]] || missing+=(ca-certificates)
        virtiofsd=$(find_virtiofsd) || missing+=(virtiofsd)
    }
    if ((${#mode[@]} == 0)); then
        command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1 ||
            fail 'No systemd user session available. Use --standalone.'
    fi
    missing_packages
    if ((${#missing[@]})); then
        printf 'Missing host dependencies: %s\n' "${missing[*]}" >&2
        [[ $check_only == false ]] || exit 1
        command -v apt-get >/dev/null && command -v sudo >/dev/null ||
            fail 'Install the equivalent packages for your distribution and rerun the installer.'
        # Keep the pipe carrying install.sh away from package manager prompts.
        sudo -- apt-get update </dev/null || fail 'Could not update the APT package index.'
        sudo -- apt-get install -y --no-remove "${missing[@]}" </dev/null ||
            fail 'Could not install host dependencies.'
        hash -r
        missing_packages
        ((${#missing[@]} == 0)) || fail "Still missing dependencies: ${missing[*]}"
    fi
    options=$("$virtiofsd" --help 2>&1) || fail 'Could not run virtiofsd.'
    [[ $options == *--translate-uid* && $options == *--translate-gid* ]] ||
        fail 'To share directories, upgrade virtiofsd to a version with --translate-uid and --translate-gid.'
    qemu-img --version >/dev/null || fail 'Could not run qemu-img.'
    # A paused, diskless VM tests KVM access for this user, not for root.
    if ! timeout 10 qemu-system-x86_64 -no-user-config -nodefaults -display none -S \
            -machine q35,accel=kvm -cpu host -nic user,model=virtio-net-pci,ipv6=off,restrict=on \
            -monitor stdio <<<quit >/dev/null; then
        if [[ ! -c /dev/kvm ]]; then
            fail 'Missing /dev/kvm. Enable VT-x or AMD-V and load kvm_intel or kvm_amd. A VM requires nested virtualization.'
        elif [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
            fail 'Read and write access to /dev/kvm required. Check kvm group membership (sudo usermod -aG kvm "$USER"), log in again and retry.'
        fi
        fail 'QEMU could not start a VM with KVM, host CPU and user networking. Check the error above.'
    fi
    if [[ $check_only == true ]]; then
        echo 'Host dependencies available. QEMU/KVM check passed.'
        exit 0
    fi

    dir=${KAPSULATE_INSTALL_DIR:-"$HOME/.local/bin"}
    [[ $dir == /* ]] || fail 'KAPSULATE_INSTALL_DIR must be an absolute path.'
    mkdir -p -- "$dir"
    tmp=$(mktemp -d "$dir/.kapsulate.XXXXXXXX")
    files=(kapsulate kapsulated .kapsulate.sha256)
    replacing=false
    cleanup() {
        if [[ $replacing == true ]]; then
            for name in "${files[@]}"; do
                if [[ -f $tmp/previous/$name ]]; then
                    if [[ ! $tmp/previous/$name -ef $dir/$name ]]; then
                        mv -fT -- "$tmp/previous/$name" "$dir/$name"
                    fi
                else
                    rm -f -- "$dir/$name"
                fi
            done
        fi
        rm -rf -- "$tmp"
    }
    trap cleanup EXIT
    if [[ -n $source_file ]]; then
        daemon_file=$(dirname -- "$source_file")/kapsulated
        [[ -f $source_file && -f $daemon_file && ! $source_file -ef $daemon_file ]] ||
            fail 'Two distinct local binaries are required, kapsulate and kapsulated.'
        cp -- "$source_file" "$tmp/kapsulate"
        cp -- "$daemon_file" "$tmp/kapsulated"
    else
        base=${KAPSULATE_RELEASE_URL:-https://github.com/PRDeving/kapsulate/releases/latest/download}
        [[ $base == https://* || $base == http://127.0.0.1:* ]] || fail 'Downloads require HTTPS.'
        for name in SHA256SUMS kapsulate-linux-amd64 kapsulated-linux-amd64; do
            wget -q -O "$tmp/$name" "${base%/}/$name" || fail "Could not download $name"
        done
        # Compare the exact two-file manifest without opening paths from the server.
        (cd "$tmp" && sha256sum kapsulate-linux-amd64 kapsulated-linux-amd64 | cmp -s - SHA256SUMS) ||
            fail 'Binary SHA-256 checksums do not match the release.'
        mv "$tmp/kapsulate-linux-amd64" "$tmp/kapsulate"
        mv "$tmp/kapsulated-linux-amd64" "$tmp/kapsulated"
    fi
    chmod 755 "$tmp/kapsulate" "$tmp/kapsulated"
    (cd "$tmp" && sha256sum kapsulate kapsulated > .kapsulate.sha256)

    exec 9<"$dir"
    flock -n 9 || fail 'Another installation is in progress.'
    # Refuse unrelated files and keep both previous binaries until the host responds.
    for name in "${files[@]}"; do
        if [[ -e $dir/$name || -L $dir/$name ]]; then
            for file in "${files[@]}"; do
                [[ -f $dir/$file && ! -L $dir/$file ]] || fail "Unrecognized or incomplete installation in $dir."
            done
            (cd "$dir" && sha256sum kapsulate kapsulated | cmp -s - .kapsulate.sha256) ||
                fail "Files in $dir have been modified. Leaving them in place."
            mkdir "$tmp/previous"
            ln -- "$dir/kapsulate" "$dir/kapsulated" "$dir/.kapsulate.sha256" "$tmp/previous/"
            break
        fi
    done
    replacing=true
    for name in "${files[@]}"; do
        mv -fT -- "$tmp/$name" "$dir/$name"
    done
    "$dir/kapsulated" install "${mode[@]}" 9<&- </dev/null || fail 'Could not install Kapsulate.'
    replacing=false
    printf 'Installed kapsulate and kapsulated in %s\n' "$dir"
    if [[ $skills != none ]]; then
        "$dir/kapsulate" skills install "$skills" 9<&- </dev/null ||
            fail 'The host is installed, but skill installation failed. Retry with kapsulate skills install.'
    fi
    if [[ :$PATH: != *:"$dir":* ]]; then
        printf 'To use them in this terminal, run export PATH=%q:$PATH\n' "$dir"
    fi
)
install_kapsulate "$@"
