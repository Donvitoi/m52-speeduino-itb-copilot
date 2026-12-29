#!/usr/bin/env bash
# Builds tunerstudio/M52-CoPilot.jar and runs its tests.
# Needs a JDK 17 or newer and TunerStudioPluginAPI.jar. TunerStudio installs that file in its lib/ folder; it is EFI Analytics' and is not kept here.
#   ./build.sh /Applications/TunerStudioMS.app/Contents/Java/lib/TunerStudioPluginAPI.jar [log.mlg ...]
set -euo pipefail
api=${1:-${TS_API_JAR:-}}
[ -f "$api" ] || { echo "Informe o caminho do TunerStudioPluginAPI.jar (pasta lib do TunerStudio)." >&2; exit 2; }
api=$(cd "$(dirname "$api")" && pwd)/$(basename "$api")
shift || true
logs=()
for log in "$@"; do logs+=("$(cd "$(dirname "$log")" && pwd)/$(basename "$log")"); done
cd "$(dirname "$0")"
bin=${JAVA_HOME:+$JAVA_HOME/bin/}
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
mkdir "$out/main" "$out/test"
"${bin}javac" --release 8 -encoding UTF-8 -Xlint:all,-options,-serial -Werror -cp "$api" -d "$out/main" src/m52copilot/*.java
"${bin}javac" --release 8 -encoding UTF-8 -Xlint:-options -cp "$api:$out/main" -d "$out/test" test/m52copilot/*.java
"${bin}java" -cp "$out/main:$out/test" m52copilot.EngineTest ${logs[@]+"${logs[@]}"}
"${bin}java" -Djava.awt.headless=true -cp "$api:$out/main:$out/test" m52copilot.HostTest
printf 'ApplicationPlugin: m52copilot.CoPilotPlugin\nImplementation-Title: M52 Co-Pilot\nImplementation-Version: %s\nCreated-By: javac\n' "$(sed -n 's/.*VERSION = "\(.*\)".*/\1/p' src/m52copilot/CoPilotPlugin.java)" > "$out/manifest"
"${bin}jar" --create --file ../M52-CoPilot.jar --manifest "$out/manifest" --date 2026-12-22T00:00:00Z -C "$out/main" m52copilot
echo "Pronto: tunerstudio/M52-CoPilot.jar"
