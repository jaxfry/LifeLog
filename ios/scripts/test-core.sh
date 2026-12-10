#!/bin/bash
set -euo pipefail
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
compiler="$(xcrun --find swiftc)"
plugin="$(dirname "$(dirname "$compiler")")/lib/swift/host/plugins/testing/libTestingMacros.dylib"
flags=()
# Some Command Line Tools SDKs omit Testing's automatic plugin search path.
if [[ -f "$plugin" ]]; then
    flags=(-Xswiftc -load-plugin-library -Xswiftc "$plugin")
fi
swift test --package-path "$project_dir" --disable-xctest "${flags[@]}" "$@"
