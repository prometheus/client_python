#!/usr/bin/env bash
# Cut a prometheus_client release.
#
# usage: tools/release.sh <version> --notes <file>
#        tools/release.sh <version> --test-only
#
# Bumps the version in pyproject.toml, commits "Release v<version>", builds the
# sdist and wheel, uploads them to TestPyPI and verifies they install from
# there. Then, after confirmation, signs and pushes the tag, uploads to PyPI and
# creates a draft GitHub release with the notes from --notes, which you publish
# after reviewing it. Keep the notes file outside the repository, or the
# clean working tree check fails. --test-only stops after the TestPyPI check,
# leaving the release commit local and unpushed, and needs no notes.
#
# Requires: git (with a GPG key for signed tags), gh, python3 with build and
# twine, and ~/.pypirc sections named [pypi] and [testpypi].

set -euo pipefail

die() { echo "error: $*" >&2; exit 1; }
step() { printf '\n==> %s\n' "$*"; }

usage="usage: $0 <version> (--notes <file> | --test-only)"
[[ $# -ge 1 ]] || die "$usage"
version=$1
shift
test_only=
notes=
while [[ $# -gt 0 ]]; do
    case $1 in
        --test-only) test_only=--test-only ;;
        --notes) [[ $# -ge 2 ]] || die "--notes needs a file"; notes=$2; shift ;;
        *) die "unknown option '$1'; $usage" ;;
    esac
    shift
done
tag="v$version"
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version must look like X.Y.Z, got '$version'"
if [[ -n $notes ]]; then
    [[ -s $notes ]] || die "release notes file '$notes' is missing or empty"
    # Make the path absolute before changing to the repository root.
    notes="$(cd "$(dirname "$notes")" && pwd)/$(basename "$notes")"
elif [[ -z $test_only ]]; then
    die "--notes <file> is required unless --test-only is given"
fi

cd "$(git rev-parse --show-toplevel)"

step "Preflight checks"
[[ $(git branch --show-current) == master ]] || die "not on master"
[[ -z $(git status --porcelain) ]] || die "working tree is not clean"
git fetch -q origin master --tags
[[ $(git rev-parse HEAD) == $(git rev-parse origin/master) ]] || die "master is not in sync with origin/master"
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "tag $tag already exists"

current=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
[[ -n $current ]] || die "could not read the current version from pyproject.toml"
newest=$(printf '%s\n%s\n' "$current" "$version" | sort -V | tail -1)
[[ $version != "$current" && $newest == "$version" ]] || die "$version is not newer than $current"

ci=$(gh run list --commit "$(git rev-parse HEAD)" --workflow ci.yaml --json conclusion --jq '.[0].conclusion // "none"')
[[ $ci == success ]] || die "CI on HEAD is '$ci', not success"
if ! python3 -m build --version >/dev/null || ! python3 -m twine --version >/dev/null; then
    die "python3 needs the build and twine packages"
fi
echo "Releasing $current -> $version"

step "Committing the version bump"
sed -i.bak "s/^version = \"$current\"$/version = \"$version\"/" pyproject.toml && rm pyproject.toml.bak
git commit -q -m "Release $tag" pyproject.toml
git log --oneline -1

step "Building the sdist and wheel"
rm -rf dist build
python3 -m build
python3 -m twine check --strict dist/*

step "Uploading to TestPyPI"
python3 -m twine upload --repository testpypi --skip-existing dist/*

step "Installing $version from TestPyPI in a scratch venv"
venv=$(mktemp -d)
trap 'rm -rf "$venv"' EXIT
python3 -m venv "$venv"
# The new version can take a minute to show up on the TestPyPI index.
for attempt in 1 2 3 4 5 6; do
    if "$venv/bin/pip" install -q --no-cache-dir \
        --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ \
        "prometheus_client==$version"; then
        break
    fi
    [[ $attempt -lt 6 ]] || die "could not install $version from TestPyPI"
    echo "Not available yet, retrying in 20s..."
    sleep 20
done
installed=$("$venv/bin/python" -c 'import importlib.metadata as m, prometheus_client; print(m.version("prometheus_client"))')
[[ $installed == "$version" ]] || die "TestPyPI install reports version $installed"
"$venv/bin/python" -c 'import prometheus_client; print(prometheus_client.generate_latest().decode()[:200])'
echo "TestPyPI install OK: https://test.pypi.org/project/prometheus-client/$version/"

if [[ $test_only == --test-only ]]; then
    echo
    echo "Stopping after TestPyPI. The release commit is local only; undo it with: git reset --hard origin/master"
    exit 0
fi

echo
read -r -p "Push $tag to GitHub, upload to PyPI and create a draft GitHub release? [y/N] " answer
[[ $answer == y || $answer == Y ]] || { echo "Stopped. Undo the local commit with: git reset --hard origin/master"; exit 1; }

step "Tagging and pushing"
git tag -s "$tag" -m "$tag"
# --atomic so that the release commit and the tag are pushed together or not at all.
git push --atomic origin master "$tag"

# From here on the tag is public, so a failure leaves a partial release. Each
# step says how to finish by hand.
release_cmd=$(printf 'gh release create %q --verify-tag --draft --title %q --notes-file %q' "$tag" "$tag" "$notes")

step "Uploading to PyPI"
python3 -m twine upload --repository pypi dist/* ||
    die "PyPI upload failed after $tag was pushed. Finish with: python3 -m twine upload --repository pypi dist/* && $release_cmd"

step "Creating the draft GitHub release"
gh release create "$tag" --verify-tag --draft --title "$tag" --notes-file "$notes" ||
    die "creating the GitHub release failed after the PyPI upload. Finish with: $release_cmd"

echo
echo "Released $tag to PyPI: https://pypi.org/project/prometheus-client/$version/"
echo "The GitHub release is a draft. Review it, then publish it with: gh release edit $tag --draft=false"
