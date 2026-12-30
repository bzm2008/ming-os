#!/bin/bash
# In the pinned disposable Debian image, authenticate exact binary packages.
set -Eeuo pipefail
[[ $PWD == /verified && -f /.dockerenv && $(dpkg --print-architecture) == amd64 && ! -e /verified/root ]]
apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any -o APT::Get::AllowUnauthenticated=false update -qq
mkdir /verified/root /verified/packages
sha256sum /var/lib/apt/lists/*_InRelease > /verified/index-sha256.txt
: > /verified/records.jsonl
fetch() {
 local package=$1 version=$2 arch=$3 required_sha=${4:-} expected actual path
 expected=$(apt-cache show "$package=$version" | awk '/^SHA256: /{print $2}' | sort -u)
 [[ $expected =~ ^[0-9a-f]{64}$ ]]
 [[ -z $required_sha || $expected == "$required_sha" ]]
 mkdir "/verified/packages/$package"
 cd "/verified/packages/$package"
 apt-get -o Acquire::Retries=3 -o APT::Get::AllowUnauthenticated=false download "$package=$version"
 shopt -s nullglob
 local debs=(*.deb)
 [[ ${#debs[@]} == 1 ]]
 path=${debs[0]}
 [[ $(dpkg-deb -f "$path" Package) == "$package" && $(dpkg-deb -f "$path" Version) == "$version" && $(dpkg-deb -f "$path" Architecture) == "$arch" ]]
 actual=$(sha256sum "$path" | cut -d' ' -f1)
 [[ $actual == "$expected" ]]
 dpkg-deb -x "$path" /verified/root
 jq -c -n --arg package "$package" --arg version "$version" --arg arch "$arch" --arg sha "$actual" '{package:$package,version:$version,architecture:$arch,sha256:$sha,index_match:true}' >> /verified/records.jsonl
}
fetch linux-image-6.12.122+deb13-amd64 6.12.122-1 amd64 0a8bcdd2e6177a15a3226a1e0e51b9b2d1d7b8f7a4c803fbcf934534f94350f1
fetch firmware-intel-graphics 20250410-2 all
fetch shim-unsigned 16.1-2~deb13u1 amd64 4e9a0742fef5419879ccef6b612bfffd0e92bf7047bf23a51f04106d33628f35
fetch intel-microcode '3.20260925.1~deb13u1' amd64
fetch amd64-microcode 3.20250311.1 amd64
jq -s -e 'length==5 and all(.[];.index_match==true)' /verified/records.jsonl >/dev/null
jq -s '{authenticated_apt_exact_versions:true,packages:.}' /verified/records.jsonl >/verified/package-proof.json
[[ $(sha256sum /verified/root/usr/share/shim/debian-uefi-ca.der | cut -d' ' -f1) == 079646974bce09b1f04da67bd722d1fb0947ae4c4010bccdbba52d5b23cbf1a2 ]]
