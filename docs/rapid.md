# Local RapidOCR for selected images

Use `engine="rapidocr"` for a single PNG or JPEG already stored with the owner's
permission. This optional CPU engine detects text, classifies its orientation
and recognizes lines. The result is evidence for human review. Compare names,
digits, signs, equations and reading order with the original image.

## Install and try it

Choose one installation per Python environment. Installation can download
packages and bundled model weights. Recognition works offline. The installed
RapidOCR release selects the model family automatically when you explicitly
request this engine. The recorded run version identifies the release, runtime,
OpenCV variant, NumPy, Pillow, model family and adapter revision.

| Installation | RapidOCR | Detector and recognizer | OpenCV wheel |
| --- | --- | --- | --- |
| `rapid` extra | 3.8.1 | PP-OCRv4 mobile | `opencv-python==4.13.0.92` |
| Windows x64 CPython 3.13 [profile](../profiles/rapid-v6.txt) | 3.10.1 | PP-OCRv6 small | `opencv-python-headless==4.13.0.92` |

For the smaller PP-OCRv4 installation, run these commands from the checkout.

```sh
uv sync --locked --extra rapid
uv run --offline --locked --extra rapid python -m unittest discover -s tests -p test_rapid.py -v
```

The PP-OCRv6 lock covers CPython 3.13 on Windows x64. Create a fresh
isolated environment. These PowerShell commands use the source checkout
and leave the main project environment untouched. Point `uv pip sync` only
at the new environment because it replaces the selected environment's packages.

```powershell
uv venv --python 3.13 .local/rapid-v6
$python = ".local/rapid-v6/Scripts/python.exe"
uv pip sync --require-hashes --only-binary :all: --python $python profiles/rapid-v6.txt
$env:PYTHONPATH = (Resolve-Path src).Path
& $python -m unittest discover -s tests -p test_rapid.py -v
```

The adapter rejects other RapidOCR releases, missing or conflicting OpenCV
variants, and installations that also contain RapidOCRLite, ONNX Runtime GPU
or DirectML packages. OpenCV variants share a module name, so mixing them
can replace files beneath an existing installation.

## Extract lines

In a project that already grants storage and extraction for the selected
document, call the library with its document ID. Omit `box` for the whole image.

```python
run = library.extract(document.id, engine="rapidocr", page=1, box=(0, 100, 720, 240))
for observation in library.observations(run.id):
    line = observation.region
    print(line.raw, line.box, line.confidence, line.warnings)
```

Only page 1 is valid. A crop uses whole pixels in left, top, right, bottom
order. Each result encloses a detected quadrilateral in an axis-aligned box
in the **original image's pixel coordinates**. Confidence is a recognizer score
between zero and one. It has no calibration guarantee. Scores below 0.8 add
`low-confidence`, and every line carries `ocr-unverified`. A blank result adds
`no-text-detected`. Check the source even if the confidence is high.

## Boundaries and failure behavior

- The library requires storage and extraction grants and runs the engine in a
  fresh worker. The default limits are 20 seconds and 384 MiB. Malformed images,
  unsupported selections and invalid observations are refused. Missing packages
  or unreviewed or damaged weights make the engine unavailable. A failed worker
  creates no successful extraction run.
- Inputs are limited to 16 MiB, one frame, 8,000,000 pixels and 8,192 pixels on
  either side. The selected rectangle needs at least 17 pixels per side and
  an aspect ratio no greater than 32 to 1. PDF input, language directories
  and manual Tesseract segmentation settings are unsupported.
- The detector works on a grayscale selection reduced to at most 896 pixels
  on its long side. It considers at most 128 candidate contours, with one
  crop per classifier or recognition batch. At most 128 lines of 4,096
  characters each are accepted. Candidate filtering can omit text even if
  fewer than 128 lines survive. Try a tighter crop for dense or faint text.
- The adapter hashes all three installed files before building CPU sessions
  from the exact checked bytes. The alphabet is embedded in the recognizer.
  No model URL, dictionary, visualization font, custom model or credential is
  required. ONNX Runtime [telemetry](https://onnxruntime.ai/docs/api/python/api_summary.html#onnxruntime.disable_telemetry_events)
  and OpenCV OpenCL are disabled. CPU inference uses a single thread.
- The worker blocks Python network calls. In an instrumented test it denied
  urllib3's import-time IPv6 loopback probe. No outbound connection, DNS lookup
  or model download was observed. The worker is a resource boundary. For
  adversarial material use additional OS-level isolation.

## Versions and attribution

The [RapidOCR 3.8.1 wheel](https://pypi.org/project/rapidocr/3.8.1/) contains
software by the RapidOCR authors under Apache-2.0. Its SHA-256 is
`650044b1fbce9e6bae5cae462dcf8be754cde11e2f23fc51f65dcc08deae2c46`.
The ONNX weights derive from [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR),
with rights held by Baidu and the applicable PaddleOCR rights holders.
RapidAI's [model notice](https://github.com/RapidAI/RapidOCR/blob/7273a2a8f96ec140036b21888f7256e4d035078f/python/MODEL_LICENSES.md)
separately identifies the registered conversions as Apache-2.0. The wheel's
`_infer` filenames match the following [registry entries](https://github.com/RapidAI/RapidOCR/blob/7273a2a8f96ec140036b21888f7256e4d035078f/python/rapidocr/default_models.yaml#L312-L370)
by SHA-256.

| Wheel model | Bytes | SHA-256 |
| --- | ---: | --- |
| `ch_PP-OCRv4_det_infer.onnx` | 4,745,517 | `d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9` |
| `ch_ppocr_mobile_v2.0_cls_infer.onnx` | 585,532 | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` |
| `ch_PP-OCRv4_rec_infer.onnx` | 10,857,958 | `48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b` |

Both profiles use [ONNX Runtime 1.30.0](https://github.com/microsoft/onnxruntime/blob/v1.30.0/LICENSE)
(MIT), [OmegaConf 2.4.0](https://pypi.org/project/omegaconf/2.4.0/) (BSD-3-Clause),
[NumPy 2.6.0](https://pypi.org/project/numpy/2.6.0/),
[Pillow 13.0.0](https://pypi.org/project/pillow/13.0.0/) (MIT-CMU) and
[opencv-python 4.13.0.92](https://pypi.org/project/opencv-python/4.13.0.92/#licensing)
or its [headless build](https://pypi.org/project/opencv-python-headless/4.13.0.92/#licensing)
(MIT packaging, Apache-2.0 OpenCV). This project ships no weights or native
wheels. Before redistributing a bundle, review every included binary and
retain applicable licenses, notices and change information. OpenCV wheels
include FFmpeg under LGPL-2.1 and non-headless Linux wheels also include Qt
under LGPL-3. The model notice excludes separate dictionaries and fonts.

## Why separate installations

The pinned [3.8.1 configuration](https://github.com/RapidAI/RapidOCR/blob/v3.8.1/python/rapidocr/config.yaml)
ships a compact PP-OCRv4 detector and recognizer with a shared, reviewed
configuration path for prebuilt sessions. The isolated Windows x64 CPython
3.13 trial used 21 hash-checked PyPI wheels totaling 94,630,216 bytes.
[RapidOCR 3.10.1](https://pypi.org/project/rapidocr/3.10.1/) uses
[different PP-OCRv6 defaults](https://github.com/RapidAI/RapidOCR/blob/v3.10.1/python/rapidocr/config.yaml)
and [headless OpenCV](https://pypi.org/project/opencv-python-headless/4.13.0.92/).
Its 27,292,350-byte wheel brings the comparable Windows set to 106,700,599
bytes. The smaller stack remains the default optional extra for its footprint.
This choice makes no claim of superior accuracy.

The adapter uses a version-specific configuration hook. Recheck the hook,
weights, alphabet, package requirements, resource limits and offline behavior
before changing either pin. In particular, [3.10 and later initialize stages
lazily](https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/usage/).

## Smoke evidence

On Windows x64 with CPython 3.13, the isolated worker recognized both lines
on synthetic 720 × 240 PNG and 2,500 × 3,100 JPEG pages, and correctly
excluded the top line from a lower crop. A 2,828 × 2,828 PNG also completed
under the default worker cap. These tests used two invented lines and Pillow's
built-in font. They establish that inference and coordinate mapping work on
those inputs. Accuracy on real documents and resource use on other platforms
remain unverified.

### PP-OCRv6 model provenance and checks

The [RapidOCR 3.10.1 wheel](https://pypi.org/project/rapidocr/3.10.1/)
is also licensed under Apache-2.0. Its SHA-256 is
`2ee479ab844a802aaffb22b8dd3ae05b5a5f73094578cfdd533c16bf8431a31d`.
A second, isolated environment reused 19 cached wheels. The recognizer's
ONNX metadata contained its alphabet. The adapter checks the three model
hashes below, verified against
[the 3.10.1 registry](https://github.com/RapidAI/RapidOCR/blob/v3.10.1/python/rapidocr/default_models.yaml)
and covered by the same model licensing notice above.

| PP-OCRv6 profile file | SHA-256 |
| --- | --- |
| `PP-OCRv6_det_small.onnx` | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `PP-OCRv6_rec_small.onnx` | `6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884` |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` |

With the downloader blocked and the same 896-pixel detector bound, the
newer engine read the invented lines, respected the crop and returned
no observations for a blank image. All five probes fit the 384 MiB cap.
The integrated library worker returned identical line text, pixel boxes,
confidence values and warnings to the separate compatibility probe on all
five images. The same synthetic test suite passed in both environments.
