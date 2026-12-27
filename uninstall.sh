#!/usr/bin/env bash

# LifeLog Agent Uninstaller
# Clean removal of LifeLog agent (and any legacy lifelog-daemon artifacts)

set -euo pipefail

# Colors and styling
readonly RED='\033[0;31m'
readonly GREEN='\033[0;32m'
readonly YELLOW='\033[1;33m'
readonly BLUE='\033[0;34m'
readonly CYAN='\033[0;36m'
readonly WHITE='\033[1;37m'
readonly BOLD='\033[1m'
readonly DIM='\033[2m'
readonly NC='\033[0m' # No Color

# Configuration
readonly LIFELOG_DIR="${LIFELOG_DIR:-$HOME/.lifelog}"
readonly SERVICE_NAME="lifelog-agent"
readonly LEGACY_SERVICE_NAME="lifelog-daemon"
readonly LAUNCHD_PLIST="$HOME/Library/LaunchAgents/com.lifelog.agent.plist"
readonly LEGACY_LAUNCHD_PLIST="$HOME/Library/LaunchAgents/com.lifelog.daemon.plist"
readonly SYSTEMD_SERVICE="$HOME/.config/systemd/user/${SERVICE_NAME}.service"
readonly LEGACY_SYSTEMD_SERVICE="$HOME/.config/systemd/user/${LEGACY_SERVICE_NAME}.service"

print_banner() {
    clear 2>/dev/null || true
    echo -e "${RED}${BOLD}"
    cat << 'EOF'
╭─────────────────────────────────────────────────────────────────╮
│                                                                 │
│  ██╗     ██╗███████╗███████╗██╗      ██████╗  ██████╗           │
│  ██║     ██║██╔════╝██╔════╝██║     ██╔═══██╗██╔════╝           │
│  ██║     ██║█████╗  █████╗  ██║     ██║   ██║██║  ███╗          │
│  ██║     ██║██╔══╝  ██╔══╝  ██║     ██║   ██║██║   ██║          │
│  ███████╗██║██║     ███████╗███████╗╚██████╔╝╚██████╔╝          │
│  ╚══════╝╚═╝╚═╝     ╚══════╝╚══════╝ ╚═════╝  ╚═════╝           │
│                                                                 │
│                        🗑️  UNINSTALLER                          │
│                                                                 │
╰─────────────────────────────────────────────────────────────────╯
EOF
    echo -e "${NC}"
    echo -e "${WHITE}${BOLD}LifeLog Agent Uninstaller${NC}"
    echo -e "${DIM}This will remove LifeLog agent and any legacy daemon files from your system${NC}"
    echo ""
}

print_step() {
    echo -e "${BLUE}${BOLD}▶${NC} ${WHITE}$1${NC}"
}

print_success() {
    echo -e "${GREEN}${BOLD}✓${NC} ${GREEN}$1${NC}"
}

print_warning() {
    echo -e "${YELLOW}${BOLD}⚠${NC} ${YELLOW}$1${NC}"
}

print_error() {
    echo -e "${RED}${BOLD}✗${NC} ${RED}$1${NC}"
}

prompt_yes_no() {
    local prompt="$1"
    local default="$2"

    while true; do
        if [[ "$default" == "y" ]]; then
            read -r -p "$prompt [Y/n]: " result || result=""
            result=${result:-y}
        else
            read -r -p "$prompt [y/N]: " result || result=""
            result=${result:-n}
        fi

        case $result in
            [Yy]* ) return 0;;
            [Nn]* ) return 1;;
            * ) echo -e "${RED}Please answer yes or no.${NC}";;
        esac
    done
}

detect_os() {
    case "$(uname -s)" in
        Linux*)  echo "linux" ;;
        Darwin*) echo "macos" ;;
        *)       echo "unknown" ;;
    esac
}

stop_agent() {
    print_step "Stopping LifeLog agent..."

    local os_type
    os_type=$(detect_os)

    case "$os_type" in
        "linux")
            if command -v systemctl &>/dev/null; then
                for svc in "$SERVICE_NAME" "$LEGACY_SERVICE_NAME"; do
                    if systemctl --user is-active --quiet "${svc}.service" 2>/dev/null \
                        || systemctl --user is-enabled --quiet "${svc}.service" 2>/dev/null; then
                        systemctl --user stop "${svc}.service" 2>/dev/null || true
                        systemctl --user disable "${svc}.service" 2>/dev/null || true
                        print_success "Systemd service stopped and disabled: ${svc}.service"
                    fi
                done
            fi
            ;;
        "macos")
            for plist_file in "$LAUNCHD_PLIST" "$LEGACY_LAUNCHD_PLIST"; do
                if [[ -f "$plist_file" ]] && command -v launchctl &>/dev/null; then
                    launchctl unload "$plist_file" 2>/dev/null || true
                    print_success "Launch Agent unloaded: $(basename "$plist_file")"
                fi
            done
            ;;
    esac

    # Terminate any running agent or legacy daemon processes (excluding this shell and parent)
    local pids
    for pattern in "/\.lifelog/lifelog-agent" "local_daemon/daemon\.py" "lifelog.*daemon\.py"; do
        pids=$(pgrep -f "$pattern" 2>/dev/null | grep -v -E "^($$|$PPID)$" || true)
        if [[ -n "$pids" ]]; then
            kill $pids 2>/dev/null || true
            sleep 1
            print_success "Terminated running process matching: $pattern"
        fi
    done
}

remove_services() {
    print_step "Removing service files..."

    local removed_systemd=false
    for service_file in "$SYSTEMD_SERVICE" "$LEGACY_SYSTEMD_SERVICE"; do
        if [[ -f "$service_file" || -L "$service_file" ]]; then
            rm -f "$service_file"
            removed_systemd=true
            print_success "Systemd service file removed: $service_file"
        fi
    done
    if $removed_systemd && command -v systemctl &>/dev/null; then
        systemctl --user daemon-reload 2>/dev/null || true
    fi

    for plist_file in "$LAUNCHD_PLIST" "$LEGACY_LAUNCHD_PLIST"; do
        if [[ -f "$plist_file" || -L "$plist_file" ]]; then
            rm -f "$plist_file"
            print_success "Launch Agent plist removed: $plist_file"
        fi
    done
}

remove_files() {
    print_step "Removing LifeLog files..."

    # Remove main directory (~/.lifelog)
    if [[ -d "$LIFELOG_DIR" ]]; then
        rm -rf "$LIFELOG_DIR"
        print_success "LifeLog directory removed: $LIFELOG_DIR"
    fi

    # Remove ~/.local/bin symlinks/launchers (current + legacy)
    for bin_name in "$SERVICE_NAME" "$LEGACY_SERVICE_NAME"; do
        local bin_path="$HOME/.local/bin/$bin_name"
        if [[ -L "$bin_path" || -e "$bin_path" ]]; then
            rm -f "$bin_path"
            print_success "Removed binary/symlink: $bin_path"
        fi
    done

    # Remove from PATH alternatives (current + legacy)
    local common_paths=("/usr/local/bin" "/opt/local/bin")
    for path in "${common_paths[@]}"; do
        for bin_name in "$SERVICE_NAME" "$LEGACY_SERVICE_NAME"; do
            if [[ -L "$path/$bin_name" ]]; then
                rm -f "$path/$bin_name" 2>/dev/null || sudo rm -f "$path/$bin_name" 2>/dev/null || true
            fi
        done
    done
}

show_summary() {
    local items_found=0

    echo -e "${WHITE}${BOLD}Found LifeLog components:${NC}"
    echo ""

    # Check directory
    if [[ -d "$LIFELOG_DIR" ]]; then
        echo -e "${YELLOW}📁 Installation directory: $LIFELOG_DIR${NC}"
        [[ -f "$LIFELOG_DIR/config.env" ]] && echo -e "${DIM}   └── Configuration file${NC}"
        [[ -d "$LIFELOG_DIR/agent" ]] && echo -e "${DIM}   └── Agent files${NC}"
        [[ -d "$LIFELOG_DIR/daemon" ]] && echo -e "${DIM}   └── Legacy daemon files${NC}"
        [[ -f "$LIFELOG_DIR/agent.log" || -f "$LIFELOG_DIR/daemon.log" ]] && echo -e "${DIM}   └── Log files${NC}"
        items_found=$((items_found + 1))
    fi

    # Check systemd services (current + legacy)
    for service_file in "$SYSTEMD_SERVICE" "$LEGACY_SYSTEMD_SERVICE"; do
        if [[ -f "$service_file" || -L "$service_file" ]]; then
            echo -e "${YELLOW}🔧 Systemd service: $service_file${NC}"
            items_found=$((items_found + 1))
        fi
    done

    # Check launchd plists (current + legacy)
    for plist_file in "$LAUNCHD_PLIST" "$LEGACY_LAUNCHD_PLIST"; do
        if [[ -f "$plist_file" || -L "$plist_file" ]]; then
            echo -e "${YELLOW}🔧 Launch Agent plist: $plist_file${NC}"
            items_found=$((items_found + 1))
        fi
    done

    # Check running processes
    for pattern in "/\.lifelog/lifelog-agent" "local_daemon/daemon\.py" "lifelog.*daemon\.py"; do
        if pgrep -f "$pattern" 2>/dev/null | grep -v -q -E "^($$|$PPID)$"; then
            echo -e "${YELLOW}🏃 Running process ($pattern)${NC}"
            items_found=$((items_found + 1))
            break
        fi
    done

    # Check symlinks in ~/.local/bin (current + legacy)
    for bin_name in "$SERVICE_NAME" "$LEGACY_SERVICE_NAME"; do
        local bin_path="$HOME/.local/bin/$bin_name"
        if [[ -L "$bin_path" || -e "$bin_path" ]]; then
            echo -e "${YELLOW}🔗 Launcher symlink: $bin_path${NC}"
            items_found=$((items_found + 1))
        fi
    done

    echo ""

    if [[ $items_found -eq 0 ]]; then
        echo -e "${GREEN}✓ No LifeLog components found${NC}"
        echo -e "${DIM}LifeLog appears to already be uninstalled.${NC}"
        return 1
    fi

    return 0
}

main() {
    print_banner

    # Check what's installed
    if ! show_summary; then
        exit 0
    fi

    echo -e "${RED}${BOLD}⚠️  This will completely remove LifeLog from your system ⚠️${NC}"
    echo -e "${DIM}This action cannot be undone.${NC}"
    echo ""

    # Confirmation
    if ! prompt_yes_no "Are you sure you want to uninstall LifeLog?" "n"; then
        echo -e "${YELLOW}Uninstallation cancelled.${NC}"
        exit 0
    fi

    echo ""
    print_step "Starting uninstallation..."

    # Uninstallation steps
    stop_agent
    remove_services
    remove_files

    echo ""
    print_success "LifeLog has been completely removed from your system"
    echo ""

    echo -e "${WHITE}${BOLD}What was removed:${NC}"
    echo -e "${GREEN}✓${NC} All agent files and directories (~/.lifelog)"
    echo -e "${GREEN}✓${NC} Configuration files, logs, and cache"
    echo -e "${GREEN}✓${NC} System services (lifelog-agent and legacy lifelog-daemon)"
    echo -e "${GREEN}✓${NC} Launcher scripts and symlinks"
    echo ""

    echo -e "${CYAN}${BOLD}Note:${NC} ${CYAN}ActivityWatch was not removed (if installed separately)${NC}"
    echo -e "${CYAN}Python packages installed by LifeLog remain installed${NC}"
    echo ""

    echo -e "${WHITE}Thank you for using LifeLog! 👋${NC}"
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
