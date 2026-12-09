// Included after stepTime in a private copy of the GeNN 5.5 Windows runner.
// This runner has no recording, axonal delays, or absolute-time-dependent kernels.
#include <exception>
extern "C" __declspec(dllexport) int studioCreateImageGraph(cudaGraphExec_t *exec, size_t *count) {
    *exec = nullptr;
    cudaGraph_t graph = nullptr;
    cudaError_t err = cudaDeviceSynchronize();
    if (err != cudaSuccess) return int(err);
    err = cudaStreamBeginCapture(cudaStreamPerThread, cudaStreamCaptureModeThreadLocal);
    if (err != cudaSuccess) return int(err);
    bool launchFailed = false;
    try {
        for (int frame = 0; frame < 251; ++frame) stepTime(frame, 0);
    } catch (const std::exception&) {
        launchFailed = true;
    }
    err = cudaStreamEndCapture(cudaStreamPerThread, &graph);
    if (err != cudaSuccess || launchFailed) {
        if (graph) cudaGraphDestroy(graph);
        return int(err != cudaSuccess ? err : cudaErrorLaunchFailure);
    }
    err = cudaGraphGetNodes(graph, nullptr, count);
    if (err == cudaSuccess && *count == 4 * 251) {
        cudaGraphNode_t nodes[4 * 251];
        err = cudaGraphGetNodes(graph, nodes, count);
        for (size_t i = 0; err == cudaSuccess && i < *count; ++i) {
            cudaGraphNodeType type;
            err = cudaGraphNodeGetType(nodes[i], &type);
            if (err == cudaSuccess && type != cudaGraphNodeTypeKernel) err = cudaErrorInvalidValue;
        }
    } else if (err == cudaSuccess) err = cudaErrorInvalidValue;
    if (err == cudaSuccess) err = cudaGraphInstantiate(exec, graph, 0);
    cudaGraphDestroy(graph);
    return int(err);
}
extern "C" __declspec(dllexport) int studioLaunchImageGraph(cudaGraphExec_t exec) {
    // GeNN's Python runtime and the generated model can use separate default streams.
    cudaError_t err = cudaDeviceSynchronize();
    if (err == cudaSuccess) err = cudaGraphLaunch(exec, cudaStreamPerThread);
    if (err == cudaSuccess) err = cudaStreamSynchronize(cudaStreamPerThread);
    return int(err);
}
extern "C" __declspec(dllexport) void studioDestroyImageGraph(cudaGraphExec_t exec) {
    if (exec) cudaGraphExecDestroy(exec);
}
extern "C" __declspec(dllexport) const char *studioGraphError(int err) {
    return cudaGetErrorString(static_cast<cudaError_t>(err));
}
