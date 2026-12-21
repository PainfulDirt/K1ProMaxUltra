"""ONNX backend of k1-detector. Runs only inside the detector venv
(/opt/k1-pi/venv-detector, onnxruntime from pip, numpy and PIL from apt).

numpy, PIL and onnxruntime are imported inside the functions, so that
py_compile (CI) and an import of this module work without them.

The model is the pytorch-YOLOv4 export of the obico (Spaghetti Detective)
failure detector: one input [1, 3, H, W] (416 x 416 expected), float32 RGB
in 0..1, and two outputs, boxes [1, N, 1, 4] (normalised x1, y1, x2, y2) and
confs [1, N, C], class 0 = "failure". If `--inspect` shows another layout on
the Pi, the gate step (Task 11) adapts _decode and records the shapes.
"""
import io
from typing import List, Sequence, Tuple

DEFAULT_HW = (416, 416)
MIN_CONF = 0.05  # boxes below this are dropped before NMS


def _session(model_path: str, threads: int = 1):
    """A low-memory session: no CPU arena and no memory pattern (both keep
    buffers sized for the largest run), and basic graph optimisation (the
    full level folds constants into copies of the weights while loading)."""
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    return ort.InferenceSession(model_path, sess_options=opts,
                                providers=["CPUExecutionProvider"])


def _hw(shape: Sequence) -> Tuple[int, int]:
    """(H, W) of an NCHW input shape; symbolic dims give 416 x 416."""
    try:
        h, w = int(shape[2]), int(shape[3])
        if h > 0 and w > 0:
            return h, w
    except (TypeError, ValueError, IndexError):
        pass
    return DEFAULT_HW


def inspect(model_path: str) -> str:
    """The model's input and output names, shapes and types, one per line."""
    session = _session(model_path)
    lines = []
    for kind, items in (("input", session.get_inputs()),
                        ("output", session.get_outputs())):
        for item in items:
            lines.append("%s %s %s %s" % (kind, item.name, list(item.shape),
                                          item.type))
    return "\n".join(lines)


def _decode(outputs, names: Sequence[str] = ()) -> List[tuple]:
    """pytorch-YOLOv4 layout: boxes [1, N, 1, 4], confs [1, N, C]; class 0."""
    import numpy as np
    by_name = dict(zip(names, outputs))
    if "boxes" in by_name and "confs" in by_name:
        boxes, confs = by_name["boxes"], by_name["confs"]
    else:
        # by rank: the 4-D output holds the boxes
        boxes, confs = sorted(outputs[:2], key=lambda a: -np.ndim(a))
    boxes = np.asarray(boxes, dtype=np.float32).reshape(-1, 4)
    conf = np.asarray(confs, dtype=np.float32)
    conf = conf.reshape(conf.shape[-2], conf.shape[-1])[:, 0]
    keep = conf >= MIN_CONF
    return [(float(c), tuple(float(v) for v in b))
            for c, b in zip(conf[keep], boxes[keep])]


class OnnxBackend:
    def __init__(self, model_path: str, threads: int = 1):
        self.session = _session(model_path, threads)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.h, self.w = _hw(inp.shape)
        self.output_names = [o.name for o in self.session.get_outputs()]

    def detect(self, jpeg: bytes) -> List[tuple]:
        import numpy as np
        from PIL import Image
        with Image.open(io.BytesIO(jpeg)) as img:
            rgb = img.convert("RGB").resize((self.w, self.h))
        x = np.asarray(rgb, dtype=np.float32) / 255.0
        x = np.ascontiguousarray(np.transpose(x, (2, 0, 1))[None, ...])
        outputs = self.session.run(None, {self.input_name: x})
        return _decode(outputs, self.output_names)
