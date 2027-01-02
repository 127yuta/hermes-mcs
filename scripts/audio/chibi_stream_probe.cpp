// Measures how far speech.cpp's streaming recognition of chibi-asr-v2 trails the audio, under the stage sandbox.
// It is not the stage engine: it prints one JSON object of timings and texts of synthetic audio and judges nothing.
//
//   chibi_stream_probe <model.gguf> [further arguments of the production command, ignored]
//
// stdin: the v3 stage input, whose header is skipped. The audio is pushed 100 ms at a time at the pace it would be
// recorded, and again for 2 s of silence that the probe makes itself.
//
// Each delay is reported twice. "audio" counts by the position of the audio pushed, which is the method's own lag. "wall"
// counts by the clock, so it adds the processing and the backlog of a recognition that does not keep up: it is when the
// text was there to show.

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <exception>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <sys/resource.h>

#include "chibi_speech_common.h"

namespace {

using chibi::check;
using chibi::fail;
using chibi::kSampleRate;
using chibi::quoted;
using Clock = std::chrono::steady_clock;

constexpr size_t kPushSamples = kSampleRate / 10;
constexpr int kChunkMs = 320;  // the one chunk chibi-asr-v2 streams in

struct Config {
    const char * name;
    const char * decoding;
    int beam;  // 0 for greedy, which takes no beam_size
};
constexpr Config kConfigs[] = {{"greedy", "greedy", 0}, {"beam4", "beam", 4}, {"beam8", "beam", 8}};

struct Point {
    double audio_ms;    // audio pushed so far
    double elapsed_ms;  // since the transcription started
    double push_ms;     // what this push took
    std::string settled;
};

double ms(Clock::duration span) { return std::chrono::duration<double, std::milli>(span).count(); }

std::string number(double value) {
    char out[32];
    std::snprintf(out, sizeof out, "%.1f", value);
    return out;
}

size_t characters(const std::string & text) {
    size_t count = 0;
    for (const char c : text) count += ((unsigned char) c & 0xC0) != 0x80;
    return count;
}

bool starts_with(const std::string & text, const std::string & prefix) { return text.compare(0, prefix.size(), prefix) == 0; }

chibi::Request configured(speech_model * model, const Config & config) {
    chibi::Request request = chibi::new_request(model);
    check(speech_request_set_string(request.get(), SPEECH_OPT_LANGUAGE, "ja"), "set language");
    check(speech_request_set_bool(request.get(), SPEECH_OPT_TIMESTAMPS, 1), "set timestamps");
    check(speech_request_set_string(request.get(), SPEECH_OPT_DECODING, config.decoding), "set decoding");
    if (config.beam > 0) check(speech_request_set_int(request.get(), SPEECH_OPT_BEAM_SIZE, config.beam), "set beam_size");
    return request;
}

// speech_transcribe() of all the audio, in the chunks of a stream or whole.
std::string batch_text(speech_model * model, const Config & config, const std::vector<float> & samples, bool chunked) {
    const chibi::Request request = configured(model, config);
    if (chunked) check(speech_request_set_int(request.get(), SPEECH_OPT_CHUNK_SIZE_MS, kChunkMs), "set chunk_size_ms");
    check(speech_request_set_audio(request.get(), samples.data(), samples.size(), kSampleRate), "speech_request_set_audio");
    check(speech_transcribe(request.get()), "speech_transcribe");
    const char * text = speech_result_text(speech_request_result(request.get()));
    return text ? text : "";
}

std::string median_and_max(std::vector<double> values) {
    if (values.empty()) return "null";
    std::sort(values.begin(), values.end());
    return "{\"median\":" + number(values[values.size() / 2]) + ",\"max\":" + number(values.back()) + "}";
}

std::string measured(speech_model * model, const Config & config, const std::vector<float> & samples) {
    const chibi::Request request = configured(model, config);
    speech_transcription * raw = nullptr;
    check(speech_transcription_start(request.get(), kSampleRate, &raw), "speech_transcription_start");
    const std::unique_ptr<speech_transcription, decltype(&speech_transcription_free)> stream(raw, speech_transcription_free);

    std::vector<Point> points;
    double processing_ms = 0;
    const Clock::time_point start = Clock::now();
    for (size_t at = 0; at < samples.size();) {
        const size_t n = std::min(kPushSamples, samples.size() - at);
        at += n;
        const double audio_ms = (double) at * 1000 / kSampleRate;
        // A block is there once it has been recorded to its end.
        std::this_thread::sleep_until(start + std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double, std::milli>(audio_ms)));
        const Clock::time_point before = Clock::now();
        check(speech_transcription_push(stream.get(), samples.data() + at - n, n), "speech_transcription_push");
        const char * text = speech_transcription_text(stream.get());
        const Clock::time_point after = Clock::now();
        processing_ms += ms(after - before);
        points.push_back({audio_ms, ms(after - start), ms(after - before), text ? text : ""});
    }
    const Clock::time_point before = Clock::now();
    check(speech_transcription_end(stream.get()), "speech_transcription_end");
    const Clock::time_point after = Clock::now();
    processing_ms += ms(after - before);

    const double total_ms = (double) samples.size() * 1000 / kSampleRate;
    const speech_result * result = speech_transcription_result(stream.get());
    if (!result) fail("the transcription has no result");
    const char * whole = speech_result_text(result);
    const std::string final_text = whole ? whole : "";

    // The tokens' times say how much audio the settled text covers. Their texts joined are the result's text.
    std::vector<size_t> ends_at;  // bytes of the text up to and including each token
    std::vector<double> end_ms;
    size_t bytes = 0;
    for (size_t i = 0; i < speech_result_token_count(result); i++) {
        double from = 0, to = 0;
        const char * text = nullptr;
        check(speech_result_token(result, i, &from, &to, &text), "speech_result_token");
        bytes += std::string(text).size();
        ends_at.push_back(bytes);
        end_ms.push_back(to * 1000);
    }

    std::string timeline, first = "null", previous;
    int rewrites = 0, not_prefix_of_final = 0;
    for (const Point & point : points) {
        rewrites += !starts_with(point.settled, previous);
        not_prefix_of_final += !starts_with(final_text, point.settled);
        previous = point.settled;
        if (first == "null" && !point.settled.empty()) {
            first = "{\"audio_ms\":" + number(point.audio_ms) + ",\"elapsed_ms\":" + number(point.elapsed_ms) + ",\"at_end\":false}";
        }
        double covered = 0;
        for (size_t k = 0; k < ends_at.size() && ends_at[k] <= point.settled.size(); k++) covered = end_ms[k];
        timeline += std::string(timeline.empty() ? "" : ",") + "[" + number(point.audio_ms) + "," + number(point.elapsed_ms) + "," +
                    number(point.push_ms) + "," + std::to_string(characters(point.settled)) + "," + number(covered) + "," +
                    number(point.audio_ms - covered) + "," + number(point.elapsed_ms - covered) + "]";
    }
    if (first == "null" && !final_text.empty()) {
        first = "{\"audio_ms\":" + number(total_ms) + ",\"elapsed_ms\":" + number(ms(after - start)) + ",\"at_end\":true}";
    }

    // For each token, how much later than its end the push that settled it was, by the audio's position and by the clock.
    std::vector<double> audio_delays, wall_delays;
    int only_at_end = 0;
    const double end_elapsed_ms = ms(after - start);
    for (size_t k = 0; k < ends_at.size(); k++) {
        const auto settled = std::find_if(points.begin(), points.end(), [&](const Point & p) { return p.settled.size() >= ends_at[k]; });
        const bool at_end = settled == points.end();
        only_at_end += at_end;
        audio_delays.push_back((at_end ? total_ms : settled->audio_ms) - end_ms[k]);
        wall_delays.push_back((at_end ? end_elapsed_ms : settled->elapsed_ms) - end_ms[k]);
    }

    const std::string chunked = batch_text(model, config, samples, true);
    const std::string batch = batch_text(model, config, samples, false);
    return "{\"audio_ms\":" + number(total_ms) + ",\"first_text\":" + first + ",\"tokens\":" + std::to_string(ends_at.size()) +
           ",\"token_delay_audio_ms\":" + median_and_max(audio_delays) +
           ",\"token_delay_wall_ms\":" + median_and_max(wall_delays) + ",\"tokens_settled_only_at_end\":" + std::to_string(only_at_end) +
           ",\"rewrites\":" + std::to_string(rewrites) + ",\"not_prefix_of_final\":" + std::to_string(not_prefix_of_final) +
           ",\"stop\":" + quoted(chibi::stop_reason(result)) + ",\"final_text\":" + quoted(final_text) + ",\"batch_chunked_text\":" + quoted(chunked) +
           ",\"matches_batch_chunked\":" + (chunked == final_text ? "true" : "false") + ",\"batch_whole_text\":" + quoted(batch) +
           ",\"matches_batch_whole\":" + (batch == final_text ? "true" : "false") + ",\"processing_ms\":" + number(processing_ms) +
           ",\"processing_ratio\":" + std::to_string(processing_ms / total_ms) + ",\"timeline\":[" + timeline + "]}";
}

std::vector<float> read_audio() {
    // The magic line and the header line, which this probe has no use for.
    for (int lines = 0; lines < 2;) {
        const int c = std::getc(stdin);
        if (c == EOF) fail("stdin: ends inside the header");
        lines += c == '\n';
    }
    std::vector<float> samples;
    unsigned char sample[2];
    while (std::fread(sample, 1, sizeof sample, stdin) == sizeof sample) {
        samples.push_back((float) (int16_t) (uint16_t) (sample[0] | (sample[1] << 8)) / 32768.0f);
    }
    if (samples.empty()) fail("stdin: no audio");
    return samples;
}

long long peak_rss_bytes() {
    struct rusage usage {};
    getrusage(RUSAGE_SELF, &usage);
    return (long long) usage.ru_maxrss;  // bytes on macOS
}

std::string report(const char * model_path) {
    const std::vector<float> speech = read_audio();
    const std::vector<float> silence((size_t) kSampleRate * 2, 0.0f);
    const chibi::Model model = chibi::load_cpu_model(model_path, 0);

    std::string configs;
    for (const Config & config : kConfigs) {
        std::string body;
        try {
            body = "\"speech\":" + measured(model.get(), config, speech);
            body += ",\"silence\":" + measured(model.get(), config, silence);
        } catch (const std::exception & error) {
            std::fprintf(stderr, "chibi_stream_probe: %s: %s\n", config.name, error.what());
            body += std::string(body.empty() ? "" : ",") + "\"error\":" + quoted(error.what());
        }
        // The peak is the process's, so it only grows from one configuration to the next.
        configs += std::string(configs.empty() ? "" : ",") + "{\"name\":" + quoted(config.name) + "," + body +
                   ",\"peak_rss_bytes_so_far\":" + std::to_string(peak_rss_bytes()) + "}";
    }
    return "{\"paced\":true,\"push_ms\":100,\"chunk_ms\":" + std::to_string(kChunkMs) +
           ",\"threads\":" + std::to_string(chibi::threads_for(0)) +
           ",\"timeline_columns\":[\"audio_ms\",\"elapsed_ms\",\"push_ms\",\"settled_chars\",\"settled_audio_ms\",\"audio_lag_ms\",\"wall_lag_ms\"]" +
           ",\"configs\":[" + configs + "],\"peak_rss_bytes\":" + std::to_string(peak_rss_bytes()) + "}\n";
}

}  // namespace

int main(int argc, char ** argv) {
    if (argc < 2) {
        std::fputs("usage: chibi_stream_probe <model.gguf>\n", stderr);
        return 2;
    }
    const int result_fd = chibi::reserve_stdout();
    if (result_fd < 0) return 1;
    try {
        chibi::write_all(result_fd, report(argv[1]));
        return 0;
    } catch (const std::exception & error) {
        std::fprintf(stderr, "chibi_stream_probe: %s\n", error.what());
        return 1;
    }
}
