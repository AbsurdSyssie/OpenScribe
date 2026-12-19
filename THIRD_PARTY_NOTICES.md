# Third-party notices and data attributions

The deployed application includes a medication-name vocabulary derived from public-sector sources. Its required PCA attribution and source/licence details are in the shipped [`app/redaction/NOTICE.md`](app/redaction/NOTICE.md). This file accompanies `app/redaction/medications.json` in the application image.

The PCA reuse statement required by NHSBSA is: **NHSBSA Copyright 2021-2026**.

The inventory below covers browser assets served from `app/static/vendor`. Each checksum is SHA-256. The archive checksums identify the exact upstream npm distributions reviewed on 11 August 2026. The listed served files were compared byte-for-byte with those distributions unless noted otherwise.

| Component | Version and source | Licence text | Provenance and checksums |
| --- | --- | --- | --- |
| Lucide | [`lucide@1.8.0`](https://registry.npmjs.org/lucide/-/lucide-1.8.0.tgz) | [ISC and Feather MIT notices](third_party_licenses/Lucide-1.8.0-LICENSE) | Archive `00b621f82e3736d9171eb9068002ed8dfc1dead3d097efe017ca0b4b53575756`; `lucide.min.js` `ab85225ecc1daa2033607856f03dd2dabcbc08e2d260a5b97e17c690aa929766`. |
| ONNX Runtime Web | [`onnxruntime-web@1.22.0`](https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-1.22.0.tgz) | [MIT](third_party_licenses/ONNX-Runtime-Web-1.22.0-LICENSE) | Archive `e293551f9d36d003e293d0f2937fee7b3dfdcef76d71d1449b55e2d4157c7aea`; served files are byte-for-byte matches: `ort.wasm.min.js` `65e09376df69107e881b5c34d2d37aed333a366b6d941073ec518168e269b87d`; `ort-wasm-simd-threaded.mjs` `30dd851d9c00622940500f71ddd2ff8820c5cb65270816080175b958705385a8`; `ort-wasm-simd-threaded.wasm` `71aef04959c5c1b6de461b6538e2058e306610034a85aad2742d0c7fd4533fe4`; `ort-wasm-simd-threaded.jsep.mjs` `1cbcba8f2c769c1eecbab66a1b1e55ef11704515bf4306373e3db3c37cf6dcd8`; `ort-wasm-simd-threaded.jsep.wasm` `b45970d0632383a057c27ca5b660b216f8e00c17cf8db9f6207b5e4abc839368`. |
| `@ricky0123/vad-web` | [`@ricky0123/vad-web@0.0.29`](https://registry.npmjs.org/@ricky0123/vad-web/-/vad-web-0.0.29.tgz) | [ISC, with Silero model MIT notice](third_party_licenses/vad-web-0.0.29-LICENSE); [generated ONNX Runtime notice](app/static/vendor/vad-web/0.0.29/bundle.min.js.LICENSE.txt) | Archive `e047a1c226fa8a5dc694d9e2f46a59c495791924453a06320af7453f40ad1590`; release commit [`5a9ab70316e767dc1d42994960decfb0485deee9`](https://github.com/ricky0123/vad/tree/5a9ab70316e767dc1d42994960decfb0485deee9). `bundle.min.js` `a6770e945ffa5767beafc0bc2c5a8372444b2593849e3db709414c29b0f3ba0b` and its generated `bundle.min.js.LICENSE.txt` `85d829adcdee0fe0a5caa95c238f9e4d49758f2b222944171f5d2e8f926e01b4`; `vad.worklet.bundle.min.js` `8a48fdc7429948a2fde3d29a84bb1a64c1f67b4ba578ccaa7548b7f989f06a74` has no named licence-file reference; `silero_vad_v5.onnx` `2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f`, also matching the tagged upstream model file. |
| SortableJS | [`sortablejs@1.15.2`](https://registry.npmjs.org/sortablejs/-/sortablejs-1.15.2.tgz) | [MIT](third_party_licenses/SortableJS-1.15.2-LICENSE) | Archive `3aad0dbcf0e86c2a6a9e01ec2d9f6e60f97a589dbb88262f66ccd7bb0d574364`; `Sortable.min.js` `ca68430703c4f5960e90735867c6e94d29b5a3de37107d8100e5a301007e9e6e`. This replaces the previously unproven local file. |
| Apache ECharts | 6.1.0 | [Apache-2.0 licence](app/static/vendor/echarts/6.1.0/LICENSE) and [NOTICE](app/static/vendor/echarts/6.1.0/NOTICE) | Existing vendor licence and notice remain beside `echarts.min.js`; do not remove either file. |

The package archive is a provenance record, not a runtime dependency. Re-vendor only from the pinned source above and update this inventory, the relevant licence text, and checksums together.

## Synthetic STT probe clip

`app/assets/stt_provider_probe.wav` is a first-party synthetic test sample. OpenScribe authored the spoken phrase, “This is a synthetic transcription test.” It contains no transcript excerpt or recorded speaker audio.

The waveform was generated offline with FFmpeg 6.1.1-3ubuntu5 built with libflite, using the bundled `kal` voice from CMU Flite 2.2 (Debian package `libflite1` 2.2-6build3). The [official Flite README](https://github.com/festvox/flite) documents the built-in `kal` voice; the [official Flite COPYING file](https://github.com/festvox/flite/blob/master/COPYING) provides the software distribution terms and third-party notices. This is provenance and attribution for the generator and voice only; it does not claim that Flite's software license separately licenses synthesized waveform output. Neither Flite nor its contributors endorse OpenScribe. Flite and FFmpeg are not bundled and are not runtime dependencies.

The clip is mono, 16 kHz, signed 16-bit little-endian PCM WAV, 2.77225 seconds. SHA-256: `1c86f9e2b7387c6c58749eb43bf531f09bb4243b1f14620a97d4ec6e53ebb6fe`.

Reproduce it offline with FFmpeg built with libflite 2.2:

```bash
ffmpeg -hide_banner -loglevel error \
  -f lavfi -i "flite=text='This is a synthetic transcription test':voice=kal" \
  -ac 1 -ar 16000 -c:a pcm_s16le -y app/assets/stt_provider_probe.wav
```
