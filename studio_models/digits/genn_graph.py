"""CUDA Graph replay for the fixed 250+1-bin MNIST GeNN 5.5 runner on Windows."""
import ctypes
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

HEADER = Path(__file__).with_suffix(".h")
ABI = "mnist-251-ptds-v1"


def fingerprint():
    return hashlib.sha256(Path(__file__).read_bytes()+HEADER.read_bytes()).hexdigest()


def check_schedule(folder, dense):
    runner = (folder/"runner.cc").read_text()
    step = re.search(r"void stepTime\(unsigned long long timestep, unsigned long long numRecordingTimesteps\)\s*\{([^}]*)\}",runner)
    if not step or not re.fullmatch(r"\s*const double t\s*=\s*timestep\s*\*\s*[\d.e+\-]+;\s*updateSynapses\(t\);\s*updateNeurons\(t\);\s*",step[1]):
        raise ValueError("unexpected generated stepTime, delay or recording schedule")
    synapses = (["updateSynapseDynamicsKernel","updatePresynapticKernel"] if dense else
                ["updatePresynapticKernel","updatePostsynapticKernel"])
    for file,expected in (("synapseUpdate.cc",synapses),("neuronUpdate.cc",["neuronSpikeQueueUpdateKernel","updateNeuronsKernel"])):
        text = (folder/file).read_text()
        if re.findall(r"(\w+)<<<",text) != expected:
            raise ValueError(f"{file}: generated kernel sequence changed")
        # Kernel argument values are baked into the graph at capture. The MNIST model
        # indexes the saved raster by its device-side frame counter, not absolute t.
        for match in re.finditer(r'__global__ void \w+\([^{}]*?\)\s*\{', text):
            body = text[match.end():]
            depth = 1
            for i,ch in enumerate(body):
                depth += (ch=="{") - (ch=="}")
                if not depth: break
            if depth or re.search(r"\bt\b", body[:i]):
                raise ValueError(f"{file}: absolute-time-dependent or unrecognised kernel")


def build_sidecar(model, cache, dense):
    # Keep the unmodified runner usable even when graph compilation is unavailable.
    generated = cache/(model.name+"_CODE")
    check_schedule(generated,dense)
    space = cache/"cuda_graph"
    folder = space/generated.name
    folder.mkdir(parents=True,exist_ok=True)
    library = folder/"runner.dll"
    signature = hashlib.sha256(ABI.encode()+fingerprint().encode()+
                                (generated/"model.sha").read_bytes()).hexdigest()
    marker = folder/"ready.json"
    if marker.exists() and library.exists():
        saved = json.loads(marker.read_text())
        if saved["signature"]==signature and hashlib.sha256(library.read_bytes()).hexdigest()==saved["runner_sha256"]:
            return space,saved
    for name in ("runner.cc","neuronUpdate.cc","synapseUpdate.cc","customUpdate.cc","init.cc","definitions.h","runner.vcxproj"):
        shutil.copyfile(generated/name,folder/name)
    shutil.copyfile(HEADER,folder/"genn_graph.h")
    with (folder/"runner.cc").open("a") as f: f.write('\n#include "genn_graph.h"\n')
    project = folder/"runner.vcxproj"
    xml = project.read_text()
    tag = "<TargetMachinePlatform>64</TargetMachinePlatform>"
    if xml.count(tag)!=1:
        raise ValueError("GeNN CUDA MSBuild project does not have the expected x64 configuration")
    project.write_text(xml.replace(tag,tag+'\n<AdditionalOptions>--default-stream per-thread %(AdditionalOptions)</AdditionalOptions>'))
    # Use the compiler selected by the pinned GeNN package for the ordinary build.
    from pygenn.genn_model import _msbuild
    result = subprocess.run([_msbuild,"/p:Configuration=Release","/m","/verbosity:quiet",str(project)],
                            capture_output=True, cwd=folder)
    if result.returncode:
        (folder/"build.log").write_bytes(result.stdout+result.stderr)
        raise RuntimeError(f"CUDA Graph build failed; see {folder/'build.log'}")
    identity = {"abi":ABI,"signature":signature,"runner_sha256":hashlib.sha256(library.read_bytes()).hexdigest()}
    marker.write_text(json.dumps(identity))
    return space,identity


class ImageGraph:
    def __init__(self, model, root):
        self.dll = ctypes.CDLL(str(root/(model.name+"_CODE")/"runner.dll"))
        self.dll.studioCreateImageGraph.argtypes = [ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(ctypes.c_size_t)]
        self.dll.studioLaunchImageGraph.argtypes = [ctypes.c_void_p]
        self.dll.studioDestroyImageGraph.argtypes = [ctypes.c_void_p]
        self.dll.studioDestroyImageGraph.restype = None
        self.dll.studioGraphError.argtypes = [ctypes.c_int]
        self.dll.studioGraphError.restype = ctypes.c_char_p
        self.handle = ctypes.c_void_p()
        count = ctypes.c_size_t()
        start = time.perf_counter()
        self.check(self.dll.studioCreateImageGraph(ctypes.byref(self.handle),ctypes.byref(count)))
        self.capture_seconds = time.perf_counter()-start
        self.nodes = count.value

    def check(self,status):
        if status: raise RuntimeError("CUDA Graph: "+self.dll.studioGraphError(status).decode())

    def advance(self, model):
        self.check(self.dll.studioLaunchImageGraph(self.handle))
        model.timestep += 251

    def close(self):
        if self.handle:
            self.dll.studioDestroyImageGraph(self.handle)
            self.handle = ctypes.c_void_p()

    def __del__(self):
        if getattr(self,"handle",None): self.close()
