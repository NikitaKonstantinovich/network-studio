// Decision-window implementation based on Tsybina et al. See LICENSE-Tsybina.txt.
#include <cmath>
#include <cstdint>
#include <cstring>
#include <new>
#include <vector>
#ifdef __CUDACC__
#include <cuda_runtime.h>
#define HD __host__ __device__
#else
#define HD
#endif
#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C"
#endif

constexpr int cells = 100;
constexpr int columns = 120;
constexpr int table_size = 101 * columns;
struct State {
    double w[4], previous_weight, ca, y, glutamate, motor, inhibitory, pre_trace, post_trace;
    int motor_ref, inhibitory_ref;
};
struct Settings { double tau, amplitude, ca_threshold, timer_ms; int mode, ticks; };
struct Output { double ca, old_weight, new_weight; int counts; };
struct Pulse {
    int phase = 0;
    double value = 0;
    HD double advance(bool previous_spike) {
        if (phase || previous_spike) {
            ++phase;
            if (phase <= 4) value -= 0.125;
            else if (phase == 5) value += 1.0;
            else value -= static_cast<double>(0.5f / 35.0f);
            if (phase == 40) { phase = 0; value = 0; }
        }
        return value;
    }
};
// Slot in the incoming weight array at target. Adjacency is checked separately.
HD int slot(int source, int target) {
    const int d = target - source;
    return d == -10 ? 0 : d == -1 ? 1 : d == 1 ? 2 : 3;
}
HD double lookup(const float *table, double weight, double delta) {
    // Match the single-precision quantisation of the published lookup table.
    const float q = fabsf((static_cast<float>(weight) / 10.0f) * 100.0f);
    int row = 100;
    if (q < 100.0f) {
        row = static_cast<int>(q);
        const float fraction = q - row;
        if (fraction > 0.5f || (fraction == 0.5f && (row & 1))) ++row;
    }
    const double column = static_cast<double>(static_cast<float>(delta)) + 60.0;
    const int cell = (column <= -1.0 || column >= 120.0) ? 0 : static_cast<int>(column);
    return 10.0 * static_cast<double>(table[row * 120 + cell]);
}
HD double weight_update(const float *table, double w, double xpre, double xpost, bool pre, bool post) {
    const double depression = pre ? lookup(table, w, 20.0 * log(fmax(xpost, 1e-10))) : 0;
    const double potentiation = post ? lookup(table, w, -20.0 * log(fmax(xpre, 1e-10))) : 0;
    return depression + potentiation - (post ? 0.005 * w : 0);
}
HD double rhs_ca(double ca, double y, double drive, double tau) { return /*RHS_CA*/; }
HD double rhs_y(double ca, double y, double drive, double tau) { return /*RHS_Y*/; }
HD void advance_cell(int index, State *states, const unsigned char *graph, const int *positions,
        const unsigned char *spikes, const float *table, Settings p, Output *results) {
    const int agent = index / cells, cell = index % cells;
    const int pos = positions[2 * agent], previous = positions[2 * agent + 1];
    if (pos < 0) return;
    State &s = states[index];
    const bool feedback = agent % 2 == 1;
    const bool paper = p.mode == 2, timer = p.mode == 0;
    if (previous >= 0 && pos == cell) {
        double &win = s.w[slot(previous, pos)];
        win = s.previous_weight + 1.5 * (win - s.previous_weight);
        if (paper) win = fmin(1.0, fmax(0.001, win));
    }
    const int edge = slot(pos, cell);
    const bool is_neighbor = graph[(agent * cells + pos) * cells + cell] != 0;
    const bool source_cell = pos == cell;
    double w = is_neighbor ? s.w[edge] : 0;
    Output out = {s.ca, w, w, 0};
    // Exact skip for a quiescent off-grid cell in the code-window mode.
    const bool steady = s.ca == 0 && s.y == 0 && rhs_ca(0,0,0,p.tau) == 0 && rhs_y(0,0,0,p.tau) == 0;
    if (!paper && !is_neighbor && !source_cell && (!feedback || timer || steady)) {
        if (timer) s.ca = fmax(0, s.ca - p.ticks);
        out.ca = s.ca; results[index] = out; return;
    }
    if (!paper) { s.motor = s.inhibitory = s.glutamate = s.pre_trace = s.post_trace = 0;
                  s.motor_ref = s.inhibitory_ref = 0; }
    Pulse source_pulse, inhibit_pulse;
    bool previous_input = false, previous_inhibit = false;
    const double leak = exp(-1.0 / 150.0), decay = exp(-1.0 / 20.0);
    // Presynaptic trace for the active source is local to this window in the published rule.
    double xpre = paper ? s.pre_trace : 0;
    for (int tick = 0; tick < p.ticks; ++tick) {
        const bool pre = spikes[(agent / 2) * p.ticks + tick] != 0;
        if (feedback) {
            const bool glut_spike = source_cell && (paper ? pre : previous_input);
            s.glutamate += -0.001 * s.glutamate + (glut_spike ? 0.2 : 0);
            const double drive = s.glutamate > 0.2 ? p.amplitude : 0;
            if (timer) s.ca = fmax(0.0, (drive ? p.timer_ms : s.ca) - 1);
            else {
                const double dy = rhs_y(s.ca,s.y,drive,p.tau);
                const double v = paper ? s.y : s.y + 0.001*dy;
                s.ca += 0.001 * rhs_ca(s.ca,v,drive,p.tau);
                s.y += 0.001 * dy;
            }
        }
        if (!is_neighbor && !paper) { previous_input = pre; continue; }
        const bool active_ca = feedback && s.ca > (timer ? 0 : p.ca_threshold);
        const double threshold = active_ca ? 7.0 / (paper ? 6.0 : 101.0) : 7.0;
        if (s.inhibitory_ref > 0) --s.inhibitory_ref;
        if (paper) {
            s.inhibitory *= leak;
            if (!s.inhibitory_ref) s.inhibitory += 0.02 + (source_cell && pre ? 1.0 : 0);
        } else s.inhibitory = (s.inhibitory + 0.02) * leak;
        const bool inhibitory_spike = (!paper || !s.inhibitory_ref) &&
            (paper ? s.inhibitory > threshold : s.inhibitory >= threshold);
        if (inhibitory_spike) { s.inhibitory = 0; s.inhibitory_ref = 40; }
        const double excitation = paper ? double(pre) : source_pulse.advance(previous_input);
        const double inhibition = paper ? double(inhibitory_spike) : 3.0 * inhibit_pulse.advance(previous_inhibit);
        s.motor *= leak;
        if (s.motor_ref > 0) --s.motor_ref;
        if (!s.motor_ref) s.motor += w * excitation - inhibition;
        const bool post = paper ? s.motor > 7.0 : s.motor >= 7.0;
        if (post) { ++out.counts; s.motor_ref = 40; s.motor = 0; }
        xpre = xpre * decay + double(pre);
        s.post_trace = s.post_trace * decay + double(post);
        if (is_neighbor && (pre || post)) {
            w += weight_update(table, w, xpre, s.post_trace, pre, post);
            if (paper) w = fmin(1.0, fmax(0.001,w));
        }
        previous_input = pre;
        previous_inhibit = inhibitory_spike;
    }
    s.previous_weight = out.old_weight;
    if (is_neighbor) s.w[edge] = w;
    // At 1 s / 20 ms, the previous-window trace of an inactive source is negligible.
    s.pre_trace = 0;
    out.new_weight = w; out.ca = s.ca; results[index] = out;
}
#ifdef __CUDACC__
__global__ void decision(int n, State *state, unsigned char *graph, int *pos,
        unsigned char *spikes, float *table, Settings p, Output *out) {
    const int index = blockIdx.x * blockDim.x + threadIdx.x;
    if (index < n) advance_cell(index,state,graph,pos,spikes,table,p,out);
}
#endif

struct Session {
    State *state{}; unsigned char *graph{}, *spikes{}; int *pos{}; float *table{}; Output *out{};
    Settings cfg{}; int n{};
};
#ifdef __CUDACC__
template<class T> bool alloc(T*& dst, size_t n) { return cudaMalloc(&dst,n*sizeof(T)) == cudaSuccess; }
template<class T> bool put(T* dst, const T* src, size_t n) { return cudaMemcpy(dst,src,n*sizeof(T),cudaMemcpyHostToDevice) == cudaSuccess; }
template<class T> void release(T* ptr) { if(ptr) cudaFree(ptr); }
#else
template<class T> bool alloc(T*& dst, size_t n) { dst = new(std::nothrow) T[n]; return dst != nullptr; }
template<class T> bool put(T* dst, const T* src, size_t n) { memcpy(dst,src,n*sizeof(T)); return true; }
template<class T> void release(T* ptr) { delete[] ptr; }
#endif
API void nav_close(Session *s) {
    if (!s) return;
    release(s->state); release(s->graph); release(s->spikes); release(s->pos); release(s->table); release(s->out); delete s;
}
API Session* nav_open(int count, int device, Settings cfg, unsigned char *graph, double *weights, float *table) {
#ifdef __CUDACC__
    if(cudaSetDevice(device) != cudaSuccess) return nullptr;
#endif
    Session *s = new(std::nothrow) Session;
    if (!s) return nullptr;
    s->n = count; s->cfg = cfg;
    const int total = count * cells;
    std::vector<State> initial(total);
    for (int i=0;i<total;++i) memcpy(initial[i].w,weights+4*i,4*sizeof(double));
    if (!(alloc(s->state,total) && alloc(s->graph,total*cells) && alloc(s->spikes,count/2*cfg.ticks)
          && alloc(s->pos,2*count) && alloc(s->table,table_size) && alloc(s->out,total)
          && put(s->state,initial.data(),total) && put(s->graph,graph,total*cells) && put(s->table,table,table_size))) {
        nav_close(s); return nullptr;
    }
    return s;
}
API int nav_step(Session *s, const int *positions, const unsigned char *spikes, Output *out) {
    const int n = s->n * cells;
    if(!put(s->pos,positions,2*s->n) || !put(s->spikes,spikes,s->n/2*s->cfg.ticks)) return 1;
#ifdef __CUDACC__
    decision<<<(n+127)/128,128>>>(n,s->state,s->graph,s->pos,s->spikes,s->table,s->cfg,s->out);
    if(cudaGetLastError() != cudaSuccess || cudaMemcpy(out,s->out,n*sizeof(Output),cudaMemcpyDeviceToHost) != cudaSuccess) return 2;
#else
    for(int i=0;i<n;++i) advance_cell(i,s->state,s->graph,s->pos,s->spikes,s->table,s->cfg,s->out);
    memcpy(out,s->out,n*sizeof(Output));
#endif
    return 0;
}
API double nav_weight_probe(float *table, double w, double pre_trace, double post_trace, int pre, int post) {
    return weight_update(table,w,pre_trace,post_trace,pre!=0,post!=0);
}
