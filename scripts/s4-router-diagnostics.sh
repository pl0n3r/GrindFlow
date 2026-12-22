#!/usr/bin/env bash
# Deliberately read-only inspection: no console/kernel boot, cache rebuild or DB access.
set -euo pipefail
umask 077

if (( $# != 1 )) || [[ "$1" != '--read-only' ]]; then
  printf 'S4_DIAG_MODE=UNKNOWN\n'
  exit 2
fi
expected="${EXPECTED_SHA:-}"
if [[ ! "$expected" =~ ^[0-9a-f]{40}$ ]]; then
  printf 'S4_DIAG_SHA=UNKNOWN\n'
  exit 2
fi
root="$(pwd -P)"
checkout="$(git -C "$root" rev-parse HEAD 2>/dev/null || true)"
if [[ "$checkout" != "$expected" ]]; then
  printf 'S4_DIAG_CHECKOUT=DRIFT\n'
  exit 1
fi
printf 'S4_DIAG_CHECKOUT=MATCH\n'

# Only print fixed categorical states for public, allowlisted tracked files.
check_tracked() {
  local label="$1" relative="$2" tracked actual
  if [[ ! -f "$relative" || ! -r "$relative" || -L "$relative" ]]; then
    printf 'S4_DIAG_%s=MISSING\n' "$label"
    return
  fi
  tracked="$(git -C "$root" rev-parse "HEAD:$relative" 2>/dev/null || true)"
  actual="$(git -C "$root" hash-object -- "$relative" 2>/dev/null || true)"
  if [[ ! "$tracked" =~ ^[0-9a-f]{40}$ || ! "$actual" =~ ^[0-9a-f]{40}$ ]]; then
    printf 'S4_DIAG_%s=UNKNOWN\n' "$label"
  elif [[ "$tracked" == "$actual" ]]; then
    printf 'S4_DIAG_%s=MATCH\n' "$label"
  else
    printf 'S4_DIAG_%s=DRIFT\n' "$label"
  fi
}
check_tracked ROUTE_IMPORT symfony/config/routes.yaml
check_tracked CONTROLLER_COLLECTIONS symfony/src/Http/Controller/LibraryCollectionsController.php
check_tracked CONTROLLER_PLANS symfony/src/Http/Controller/PlanLimitsAdminController.php
check_tracked CONTROLLER_AUTOMATION symfony/src/Http/Controller/PublishingAutomationController.php
check_tracked CONTROLLER_PRIVACY symfony/src/Http/Controller/PrivacyRightsController.php
check_tracked CONTROLLER_DSR symfony/src/Http/Controller/DataSubjectRequestsController.php
check_tracked CONTROLLER_REPORTS symfony/src/Http/Reports/CrossModuleReportController.php
check_tracked COMPOSER_LOCK symfony/composer.lock

if [[ -f symfony/vendor/autoload.php && -r symfony/vendor/autoload.php && ! -L symfony/vendor/autoload.php ]]; then
  printf 'S4_DIAG_AUTOLOAD=MATCH\n'
else
  printf 'S4_DIAG_AUTOLOAD=MISSING\n'
fi
if [[ -f .release-sha && -r .release-sha && ! -L .release-sha ]]; then
  release="$(head -n 1 .release-sha 2>/dev/null || true)"
  if [[ "$release" == "$expected" ]]; then
    printf 'S4_DIAG_RELEASE_MARKER=MATCH\n'
  else
    printf 'S4_DIAG_RELEASE_MARKER=DRIFT\n'
  fi
else
  printf 'S4_DIAG_RELEASE_MARKER=MISSING\n'
fi

cache='symfony/var/cache/prod'
cache_route_labels=(COLLECTIONS PLANS AUTOMATION PRIVACY DSR REPORTS)

cache_routes_unknown() {
  local label
  for label in "${cache_route_labels[@]}"; do
    printf 'S4_DIAG_CACHE_ROUTE_%s=UNKNOWN\n' "$label"
  done
}

cache_inventory_fallback() {
  printf 'S4_DIAG_CACHE_ROUTER_FILES=%s\n' "$1"
  cache_routes_unknown
}

# Capture enumeration and inspection atomically: do not print partial batches.
scan_cache_routes() (
  set -euo pipefail
  local router_file entry label route state grep_rc parent size file_count=0
  local -a router_files=()
  # Older Bash without lastpipe fails closed rather than losing the array.
  shopt -s lastpipe || return 1
  find "$cache" -maxdepth 3 -type f \( -iname '*route*.php' -o -iname '*matcher*.php' \) -print0 2>/dev/null |
    while IFS= read -r -d '' router_file || [[ -n "${router_file:-}" ]]; do
      (( file_count < 128 )) || return 1
      file_count=$((file_count + 1))
      router_files+=("$router_file")
    done || return 1

  if [[ -z "${router_files[0]+present}" ]]; then
    cache_inventory_fallback MISSING
    exit 0
  fi

  for router_file in "${router_files[@]}"; do
    [[ "$router_file" == "$cache/"* && "$router_file" != *"/../"* &&
       -f "$router_file" && -r "$router_file" && ! -L "$router_file" ]] || return 1
    parent="$(dirname -- "$router_file")"
    while [[ "$parent" == "$cache/"* ]]; do
      [[ -d "$parent" && ! -L "$parent" ]] || return 1
      parent="$(dirname -- "$parent")"
    done
    size="$(stat -c %s -- "$router_file" 2>/dev/null || stat -f %z "$router_file" 2>/dev/null)" || return 1
    [[ "$size" =~ ^[0-9]{1,8}$ ]] && (( size <= 1048576 )) || return 1
  done
  printf 'S4_DIAG_CACHE_ROUTER_FILES=MATCH\n'
  for entry in \
    'COLLECTIONS|/api/admin/library/collections' \
    'PLANS|/api/admin/plans' \
    'AUTOMATION|/api/admin/rules/automation' \
    'PRIVACY|/privacidad-y-mis-derechos' \
    'DSR|/api/admin/privacy/data-subject-requests/csrf' \
    'REPORTS|/api/admin/reports/cross-module'; do
    label="${entry%%|*}"
    route="${entry#*|}"
    state=UNKNOWN
    if [[ -n "${router_files[0]+present}" ]]; then
      if LC_ALL=C grep -Fq -- "$route" "${router_files[@]}" 2>/dev/null; then
        state=MATCH
      else
        grep_rc=$?
        (( grep_rc == 1 )) || return 1
      fi
    fi
    printf 'S4_DIAG_CACHE_ROUTE_%s=%s\n' "$label" "$state"
  done
)

# Reject unexpected stdout even if a command returns zero.
valid_cache_routes() {
  local output="$1" label line index=0
  local -a lines=()
  mapfile -t lines <<< "$output"
  (( ${#lines[@]} == ${#cache_route_labels[@]} + 1 )) || return 1
  [[ "${lines[0]}" =~ ^S4_DIAG_CACHE_ROUTER_FILES=(MATCH|MISSING|UNKNOWN)$ ]] || return 1
  for label in "${cache_route_labels[@]}"; do
    index=$((index + 1))
    line="${lines[index]}"
    [[ "$line" == "S4_DIAG_CACHE_ROUTE_${label}=MATCH" ||
       "$line" == "S4_DIAG_CACHE_ROUTE_${label}=UNKNOWN" ]] || return 1
  done
}

if [[ -L symfony || -L symfony/var || -L symfony/var/cache || -L "$cache" ]]; then
  printf 'S4_DIAG_CACHE=UNKNOWN\n'
  cache_inventory_fallback UNKNOWN
elif [[ -d "$cache" ]]; then
  printf 'S4_DIAG_CACHE=MATCH\n'
  if cache_routes="$(scan_cache_routes 2>/dev/null)" &&
     valid_cache_routes "$cache_routes"; then
    printf '%s\n' "$cache_routes"
  else
    cache_inventory_fallback UNKNOWN
  fi
else
  printf 'S4_DIAG_CACHE=MISSING\n'
  cache_inventory_fallback MISSING
fi
# Static linkage only: never load PHP, start a kernel, or infer the web
# process's selected container/OPcache. Unsupported layouts fail closed.
scan_matcher_linkage() {
  python3 -I -S -B - "$root" <<'STATIC_PY'
import os
import re
import stat
import sys
from contextlib import contextmanager

LIMIT = 1024 * 1024
CACHE = "symfony/var/cache/prod"
ENTRY = "GrindFlow_KernelProdContainer.php"
MATCHER = "url_matching_routes.php"
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class Unknown(Exception):
    pass


def require(condition):
    if not condition:
        raise Unknown()


@contextmanager
def directory(base, path):
    fd = os.dup(base)
    try:
        for part in path.split("/"):
            child = os.open(part, FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read(base, path):
    parent, _, name = path.rpartition("/")
    with directory(base, parent) if parent else directory(base, ".") as fd:
        handle = os.open(name, FLAGS, dir_fd=fd)
        with os.fdopen(handle, "rb") as stream:
            before = os.fstat(stream.fileno())
            require(stat.S_ISREG(before.st_mode) and before.st_size <= LIMIT
                    and before.st_mode & 0o444 and before.st_nlink == 1)
            data = stream.read(LIMIT + 1)
            after = os.fstat(stream.fileno())
            require(len(data) == before.st_size <= LIMIT
                    and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                    == (after.st_size, after.st_mtime_ns, after.st_ctime_ns))
        return data.decode("utf-8", errors="strict")


# Quoted literals are single tokens; comments are not linkage evidence.
TOKEN = re.compile(r"""/\*.*?\*/|//[^\n]*|\#[^\n]*|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|\w+|[^\s]""",
                   re.DOTALL | re.ASCII)


def tokens(source):
    result = [m.group() for m in TOKEN.finditer(source)
              if not m.group().startswith(("/*", "//", "#"))]
    require(len(result) < 180000 and not any(t in {"'", '"'} for t in result))
    # Unsupported PHP heredoc/nowdoc syntax: do not interpret it as code.
    require(not any(result[i:i+3] == ["<", "<", "<"] for i in range(len(result))))
    return result


def count(source, literal):
    pattern = tokens(literal)
    return sum(source[i:i+len(pattern)] == pattern
               for i, value in enumerate(source) if value == pattern[0])


def method(source, name):
    prefix = ["function", name, "("]
    positions = [i for i, t in enumerate(source) if t == "function"
                 and source[i:i+3] == prefix]
    require(len(positions) == 1)
    start = source.index("{", positions[0] + 3)
    depth = 1
    for i in range(start + 1, len(source)):
        depth += (source[i] == "{") - (source[i] == "}")
        if depth == 0:
            return source[start+1:i]
    raise Unknown()


def presence(matcher, path, name):
    # Only direct entries of the generated static-route array can prove a
    # literal match; a nested expression or detached string is inconclusive.
    pattern = tokens(f"'{path}' => [[['_route' => '{name}'")
    depth, hits = 1, 0
    for i in range(8, len(matcher)):
        if depth == 1 and matcher[i:i+len(pattern)] == pattern:
            hits += 1
        depth += (matcher[i] == "[") - (matcher[i] == "]")
        if depth == 0:
            break
    require(depth == 0)
    if hits == 1 and count(matcher, f"'{name}'") == 1:
        return "MATCH"
    if not count(matcher, f"'{path}'") and not count(matcher, f"'{name}'"):
        return "MISSING"
    return "UNKNOWN"


def inspect(root):
    with directory(root, CACHE) as cache_fd:
        # Enumerate only the canonical root, with a strict count bound.
        containers = []
        with os.scandir(cache_fd) as entries:
            for index, entry in enumerate(entries):
                require(index < 128)
                if entry.name.startswith("Container"):
                    require(re.fullmatch(r"Container[A-Za-z0-9]{1,32}", entry.name)
                            and entry.is_dir(follow_symlinks=False))
                    containers.append(entry.name)
        if not containers:
            return ("MISSING", "UNKNOWN", "UNKNOWN")
        require(len(containers) == 1)
        namespace = containers[0]
        stub = tokens(read(cache_fd, ENTRY))
        require(count(stub, f"include __DIR__.'/{namespace}/{ENTRY}'") == 1
                and count(stub, f"return new \\{namespace}\\GrindFlow_KernelProdContainer([") == 1
                and count(stub, f"], __DIR__.\\DIRECTORY_SEPARATOR.'{namespace}');") == 1)
        compiled = tokens(read(cache_fd, namespace + "/" + ENTRY))
        require(count(compiled, f"namespace {namespace};") == 1
                and count(compiled, "class GrindFlow_KernelProdContainer extends Container") == 1
                and count(method(compiled, "__construct"),
                          r"$this->targetDir = \dirname($containerDir);") == 1
                and count(compiled, "$this->targetDir =") == 1)
        router = method(compiled, "getRouterService")
        require(count(router, r"$instance = new \Symfony\Bundle\FrameworkBundle\Routing\Router(") == 1
                and count(router, "$instance =") == 1
                and count(router, "'cache_dir'") == 1
                and count(router, "'cache_dir' => $container->targetDir.''") == 1
                and count(router, "'debug' => false") == 1
                and count(router, "'matcher_class'") == 1
                and count(router, r"'matcher_class' => 'Symfony\\Bundle\\FrameworkBundle\\Routing\\RedirectableCompiledUrlMatcher'") == 1
                and count(router, "$container->services['router'] = $instance") == 1
                and count(router, "setOption(") == 0)

        # This concrete Symfony layout derives the filename in the base
        # Router implementation. Confirm the literal link, not a candidate grep.
        framework = tokens(read(root, "symfony/vendor/symfony/framework-bundle/Routing/Router.php"))
        require(count(framework, r"use Symfony\Component\Routing\Router as BaseRouter;") == 1
                and count(framework, "class Router extends BaseRouter") == 1
                and count(framework, "function getMatcher(") == 0)
        base = tokens(read(root, "symfony/vendor/symfony/routing/Router.php"))
        getter = method(base, "getMatcher")
        require(count(getter, "$cache = $this->getConfigCacheFactory()->cache($this->options['cache_dir'].'/url_matching_routes.php',") == 1
                and count(getter, "$cache =") == 1
                and count(getter, "return $this->matcher = new $this->options['matcher_class'](self::getCompiledRoutes($cache->getPath()), $this->context);") == 1)
        try:
            matcher = tokens(read(cache_fd, MATCHER))
        except FileNotFoundError:
            return ("MISSING", "UNKNOWN", "UNKNOWN")
        require(matcher[:8] == tokens("<?php return [false, ["))
        return ("MATCH",
                presence(matcher, "/api/admin/reports/cross-module", "grindflow_cross_module_report"),
                presence(matcher, "/api/admin/plans", "grindflow_plan_limits_list"))


states = ("UNKNOWN",) * 3
try:
    root_fd = os.open(sys.argv[1], FLAGS | os.O_DIRECTORY)
    try:
        states = inspect(root_fd)
    finally:
        os.close(root_fd)
except (OSError, ValueError, Unknown):
    pass
for field, state in zip(("LINKAGE", "REPORTS", "PLANS"), states):
    print(f"S4_DIAG_CACHE_MATCHER_{field}={state}")
STATIC_PY
}

# Python absence, malformed output, and inspection errors remain UNKNOWN.
matcher_pattern=$'^S4_DIAG_CACHE_MATCHER_LINKAGE=(MATCH|MISSING|UNKNOWN)\nS4_DIAG_CACHE_MATCHER_REPORTS=(MATCH|MISSING|UNKNOWN)\nS4_DIAG_CACHE_MATCHER_PLANS=(MATCH|MISSING|UNKNOWN)$'
if matcher_linkage="$(scan_matcher_linkage 2>/dev/null)" &&
   [[ "$matcher_linkage" =~ $matcher_pattern ]] &&
   { [[ "$matcher_linkage" == S4_DIAG_CACHE_MATCHER_LINKAGE=MATCH$'\n'* ]] ||
     [[ "$matcher_linkage" == S4_DIAG_CACHE_MATCHER_LINKAGE=*"$(
       printf '\nS4_DIAG_CACHE_MATCHER_REPORTS=UNKNOWN\nS4_DIAG_CACHE_MATCHER_PLANS=UNKNOWN'
     )" ]]; }; then
  printf '%s\n' "$matcher_linkage"
else
  printf 'S4_DIAG_CACHE_MATCHER_%s=UNKNOWN\n' LINKAGE REPORTS PLANS
fi
printf 'S4_DIAG_READ_ONLY=MATCH\n'
