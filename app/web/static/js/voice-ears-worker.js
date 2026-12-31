// Speech recognition of the public demo: Whisper in a worker of the visitor's browser. The sound never leaves it.
// Every file comes from this site; nothing is fetched from anywhere else.
import { pipeline, env } from "/voices/transformers.web.min.js";

env.allowRemoteModels = false;
env.allowLocalModels = true;
env.localModelPath = "/voices/stt/";
env.backends.onnx.wasm.wasmPaths = "/voices/";
env.backends.onnx.wasm.numThreads = 1;

let recogniser = null;
const sizes = {};

function load() {
  if (!recogniser) recogniser = pipeline("automatic-speech-recognition", "whisper-base", {
    device: "wasm", dtype: "q8",
    progress_callback: (p) => {
      if (p.status !== "progress" || !p.file.endsWith(".onnx")) return;
      sizes[p.file] = [p.loaded, p.total];
      const [done, all] = Object.values(sizes).reduce((a, b) => [a[0] + b[0], a[1] + b[1]], [0, 0]);
      postMessage({ progress: Math.min(99, Math.round(done / Math.max(all, 77e6) * 100)) });
    }
  }).catch((e) => { recogniser = null; throw e; });
  return recogniser;
}

onmessage = async ({ data }) => {
  try {
    const hear = await load();
    if (!data.audio) return postMessage({ id: data.id });
    const out = await hear(data.audio, { language: data.language === "en" ? "english" : "german", task: "transcribe", max_new_tokens: 120 });
    postMessage({ id: data.id, text: out.text });
  } catch (e) { postMessage({ id: data.id, error: String((e && e.message) || e) }); }
};
