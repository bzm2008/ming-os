# Tencent Meeting upgrade witness

This private test is specific to release candidate 84ad76c9fafe and two
amd64 package identities reviewed in run 52719448055. The old copy is a
compatibility input from the public Kylin V10-SP1 Partner index examined
in run 52715577932. The upstream index and the public keyring came from
the same distributor. No trust root, repository, old DEB, or consent is
installed in Ming OS or added to the Store by this test.

* Only immutable digests, sizes and file metadata live in the repository.
  Neither package nor a copy of any private application profile is returned.
* A fresh hosted worker checks the archives again as data, with network
  access disabled for parsing. Only the older 3.26.10.400 is available as
  a read-only local package in the disposable guest. The updated release
  3.26.10.401 must come from the normal pinned Tencent CDN via Ming Store.
* The old installation, canceled update, new installation, cold reopen and
  uninstall use one guest disk across boots. The old and new executables
  must run offline as the synthetic owner. No sign-in, vendor UI consent,
  meeting, recording or actual microphone or camera is tested.
* A successful run requires evidence of a single HTTPS transfer after
  consent, an independent digest before installation, clean package actions,
  normal exits, and retained configuration samples. Missing evidence fails
  the relevant check. No purge or forced exit substitutes for removal.
* A technical pass never certifies distribution rights or counts as a new
  app. The existing public C04 already offered Tencent Meeting.

Run the non-executing checks from the repository root with
`python3 -IB -m unittest discover -s tests -p 'test_meeting*27.py'`. The
guest entry point is restricted to its hosted CI job and candidate.
