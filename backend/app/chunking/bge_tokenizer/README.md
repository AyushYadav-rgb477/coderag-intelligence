# Tokenizer of BAAI/bge-small-en-v1.5

| | |
|---|---|
| File | `tokenizer.json`, unchanged |
| Source | <https://huggingface.co/BAAI/bge-small-en-v1.5> |
| Revision | `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a` |
| SHA-256 | `d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66` |
| Git blob ID | `688882a79f44442ddc1f60d70334a7ff5df0fb47`, the same as in that revision |
| Checked | 2027-01-01 |

`app/chunking/tokenizer.py` checks the SHA-256 whenever it loads the file. Another revision needs a
new hash there, a new `CHUNKER_VERSION` and a new check of the licenses.

## Licenses

- **Model:** its page names the MIT license and the FlagEmbedding project. [LICENSE-MIT.txt](LICENSE-MIT.txt)
  is the license of that project at commit `c086741f5e117b7b8ce1745ea00b6c262f281a01`. It allows
  redistribution with its copyright notice.
- **Vocabulary:** it is identical to `vocab.txt` of Google's
  [bert-base-uncased](https://huggingface.co/google-bert/bert-base-uncased) at revision
  `86b5e0934494bd15c9632b12f734a8a67f723594`, which has the Apache License 2.0.
  [LICENSE-APACHE-2.0.txt](LICENSE-APACHE-2.0.txt) is the file of
  [google-research/bert](https://github.com/google-research/bert). That project has no `NOTICE`
  file. BAAI publishes the vocabulary inside `tokenizer.json`, which is another format.
