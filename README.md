# Maps of open pull requests

This branch is the site at https://rubix982.github.io/prmap/; prmap's code is on `main`.

Each of the first six pages maps one open pull request: the methods it adds, changes or removes, everything in the repository
that calls them, and the routes they are reached from. They were made with [prmap](https://github.com/Rubix982/prmap), an open-source tool I'm building, to ask
the people reviewing these pull requests whether a map shows them anything the diff doesn't.

Open them at https://rubix982.github.io/prmap/. Each page is a single static file and loads nothing from
the network.

- [encode/httpx #3927](httpx-3927.html): Harden decompression bounds, Content-Encoding depth, URL/header parsing, and DigestAuth ([the pull request](https://github.com/encode/httpx/pull/3927), commit be05123a6d)
- [FasterXML/jackson-databind #6075](jackson-databind-6075.html): Fix #4889: Support single-Map `@JsonAnySetter` methods ([the pull request](https://github.com/FasterXML/jackson-databind/pull/6075), commit 726cd0a2fb)
- [tokio-rs/axum #4016](axum-4016.html): axum: invoke nested router fallback on missing root/slash path ([the pull request](https://github.com/tokio-rs/axum/pull/4016), commit b0134444b1)
- [apache/dolphinscheduler #18793](dolphinscheduler-18793.html): [Fix-18792][Tools] Preserve workflow and task ownership in lineage migration ([the pull request](https://github.com/apache/dolphinscheduler/pull/18793), commit 3fb054fcce)
- [google/gson #3206](gson-3206.html): Avoid creating the discarded reflective adapter for the runtime type ([the pull request](https://github.com/google/gson/pull/3206), commit b622df8b22)
- [clap-rs/clap #6597](clap-6597.html): fix(defer): Append inherited global arguments after deferred children's ([the pull request](https://github.com/clap-rs/clap/pull/6597), commit 83f9380860)
- [The demo](demo.html): a small made-up pull request to a shop, from prmap's own [example repository](https://github.com/Rubix982/prmap/tree/main/examples), showing each thing a map can point out

Each page contains code from the pull request it maps, which belongs to its authors under that project's
licence. For a question or a correction, open an issue in [prmap](https://github.com/Rubix982/prmap/issues).
