"""Brand intake contains metadata only, never a trusted installation on its own."""
from pathlib import Path
import json
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT/"tools/qa/brands27"
src = runpy.run_path(str(FOLDER/"sources.py"))


def test_every_final_path_is_an_exact_https_deb():
    for name, (entry,url,size,checksum) in src["STATIC"].items():
        assert src["validate_url"](url,url) == url and url.endswith(".deb")
        if name != "wps":
            assert 8 < size < 950*1024**2
        for bad in (url+"?signature=x",url+"#foo",url+".other",url.replace("https:","http:"),
                    url.replace("https://","https://someone@"),url+"/..",url+"\n"):
            with pytest.raises(ValueError):
                src["validate_url"](bad,url)
        assert src["validate_url"](url+"?temporary=1",url,True).split("?")[0] == url


def test_workbuddy_requires_publisher_hash_and_full_build_number():
    source,url,size,checksum=src["STATIC"]["workbuddy"]
    obj=dict(url=url,version="5.11.8.45417984",productVersion="5.11.8.45417984",sha256hash=checksum)
    assert src["release"]("workbuddy",lambda _:json.dumps(obj))==(url,url,size,checksum)
    for diff in ({"url":"https://other.test/bin.deb"},{"sha256hash":""},{"productVersion":"6.0"}):
        with pytest.raises(ValueError):
            src["release"]("workbuddy",lambda _:json.dumps(dict(obj,**diff)))


def test_no_installer_upload_or_evaluation():
    w=(ROOT/".github/workflows/ming-27-brand-audit.yml").read_text()
    assert "path: $" + "{{ runner.temp }}/packet/report.json" in w
    assert "persist-credentials: false" in w and "--network none" in w
    assert "secrets." not in w and "sudo " not in w
    assert "--no-sandbox" not in (FOLDER/"official.cjs").read_text()
    assert "eval(" not in (FOLDER/"sources.py").read_text()
