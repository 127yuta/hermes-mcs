// Shared by the speech.cpp programs in this folder: failures, the model on the CPU, a request, JSON strings and a
// stdout that carries the result alone.
#pragma once

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>

#include <unistd.h>

#include "speech.h"

namespace chibi {

constexpr int kSampleRate = 16000;
constexpr int kDefaultThreads = 4;

using Model = std::unique_ptr<speech_model, decltype(&speech_model_free)>;
using Request = std::unique_ptr<speech_request, decltype(&speech_request_free)>;

[[noreturn]] inline void fail(const std::string & what) { throw std::runtime_error(what); }

inline void check(speech_status status, const char * step) {
    if (status == SPEECH_OK) return;
    const char * name = speech_status_name(status);
    const char * option = speech_last_error_option();
    fail(std::string(step) + ": " + (name ? name : "unknown status") + ": " + speech_last_error() + " (input " +
         (option ? option : "-") + ")");
}

inline void log_to_stderr(speech_log_level level, const char * text, void *) {
    if (level >= SPEECH_LOG_WARN) std::fputs(text, stderr);
}

// The requested number of threads (0 for the default), no more than the machine has.
inline int threads_for(int requested) {
    const int cores = std::max(1, (int) std::thread::hardware_concurrency());
    return std::min(requested > 0 ? requested : kDefaultThreads, cores);
}

inline Model load_cpu_model(const char * path, int requested_threads) {
    speech_log_set(log_to_stderr, nullptr);
    speech_load_params * raw_params = nullptr;
    check(speech_load_params_new(&raw_params), "speech_load_params_new");
    const std::unique_ptr<speech_load_params, decltype(&speech_load_params_free)> params(raw_params, speech_load_params_free);
    check(speech_load_params_set_device(params.get(), "cpu"), "speech_load_params_set_device");
    check(speech_load_params_set_threads(params.get(), threads_for(requested_threads)), "speech_load_params_set_threads");
    speech_model * model = nullptr;
    check(speech_model_load(path, params.get(), &model), "speech_model_load");
    return Model(model, speech_model_free);
}

inline Request new_request(speech_model * model) {
    speech_request * request = nullptr;
    check(speech_request_new(model, &request), "speech_request_new");
    return Request(request, speech_request_free);
}

// Why the request ended, as the library names it: "complete", or what stopped it before that.
inline std::string stop_reason(const speech_result * result) {
    const char * name = speech_stop_name(speech_result_stop(result));
    return name ? name : "unknown";
}

inline std::string quoted(const std::string & text) {
    std::string out = "\"";
    for (const char c : text) {
        if (c == '"' || c == '\\') {
            out += '\\';
            out += c;
        } else if ((unsigned char) c < 0x20) {
            char escape[8];
            std::snprintf(escape, sizeof escape, "\\u%04x", (unsigned) c);
            out += escape;
        } else {
            out += c;
        }
    }
    return out + "\"";
}

// Keeps stdout for the result: the returned descriptor writes there, and whatever a library prints to stdout goes to
// stderr. Negative on failure.
inline int reserve_stdout() {
    const int result = dup(STDOUT_FILENO);
    if (result >= 0 && dup2(STDERR_FILENO, STDOUT_FILENO) < 0) return -1;
    return result;
}

inline void write_all(int fd, const std::string & data) {
    size_t done = 0;
    while (done < data.size()) {
        const ssize_t wrote = write(fd, data.data() + done, data.size() - done);
        if (wrote < 0 && errno == EINTR) continue;
        if (wrote <= 0) fail("stdout: cannot write");
        done += (size_t) wrote;
    }
}

}  // namespace chibi
