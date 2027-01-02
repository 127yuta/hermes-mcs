// Speech recognition stage engine: chibi-asr-v2 through speech.cpp's C API, speaking the v3 stage protocol of
// mcs/homecare/core/homecare_audio_isolation.py.
//
//   chibi_asr_engine <model.gguf> --protocol 3 --stage asr
//
// stdin:  "MCSAUDIO3\n", one line of JSON (the header of encode_stage_header), then total_samples of s16le 16 kHz mono.
// stdout: the JSON array that validate_asr accepts, and nothing else. Failures exit 1 with an empty stdout.
//
// It runs under a sandbox that lets it read this executable and the model alone: it writes no file, opens no network
// connection and reads no environment variable. Built by build_chibi_engine.sh.

#include <algorithm>
#include <cerrno>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <unistd.h>

#include "speech.h"

namespace {

constexpr int kSampleRate = 16000;
constexpr long long kMaxSamples = 60LL * 60 * kSampleRate;  // MAX_SAMPLES of the isolation module
constexpr size_t kMaxHeaderBytes = 64 * 1024;
constexpr int kMaxDepth = 8;
constexpr int kDefaultThreads = 4;
constexpr int kMaxThreads = 64;

[[noreturn]] void fail(const std::string & what) { throw std::runtime_error(what); }

// ---- a small strict JSON reader ----------------------------------------------------------------------------------

struct Value {
    enum Kind { Null, Boolean, Number, String, Array, Object };
    Kind kind = Null;
    bool integral = false;  // a number written without a fraction or an exponent
    long long integer = 0;
    std::string text;
    std::vector<std::string> keys;  // of an object, beside items
    std::vector<Value> items;

    const Value * member(const char * key) const {
        for (size_t i = 0; i < keys.size(); i++) {
            if (keys[i] == key) return &items[i];
        }
        return nullptr;
    }
};

class Reader {
public:
    explicit Reader(const std::string & source) : source_(source) {}

    Value document() {
        Value out = value(0);
        skip();
        if (at_ != source_.size()) fail("header: text after the JSON value");
        return out;
    }

private:
    const std::string & source_;
    size_t at_ = 0;

    char peek() const { return at_ < source_.size() ? source_[at_] : '\0'; }

    char next() {
        if (at_ >= source_.size()) fail("header: the JSON ends too early");
        return source_[at_++];
    }

    void skip() {
        while (peek() == ' ' || peek() == '\t' || peek() == '\r' || peek() == '\n') at_++;
    }

    void expect(const char * word) {
        for (; *word; word++) {
            if (next() != *word) fail("header: not JSON");
        }
    }

    Value value(int depth) {
        if (depth > kMaxDepth) fail("header: nested too deeply");
        skip();
        Value out;
        switch (peek()) {
            case '{':
                out.kind = Value::Object;
                at_++;
                skip();
                if (peek() == '}') {
                    at_++;
                    return out;
                }
                for (;;) {
                    skip();
                    const std::string key = string();
                    if (out.member(key.c_str())) fail("header: a key appears twice");
                    skip();
                    expect(":");
                    out.items.push_back(value(depth + 1));
                    out.keys.push_back(key);
                    skip();
                    const char c = next();
                    if (c == '}') return out;
                    if (c != ',') fail("header: not JSON");
                }
            case '[':
                out.kind = Value::Array;
                at_++;
                skip();
                if (peek() == ']') {
                    at_++;
                    return out;
                }
                for (;;) {
                    out.items.push_back(value(depth + 1));
                    skip();
                    const char c = next();
                    if (c == ']') return out;
                    if (c != ',') fail("header: not JSON");
                }
            case '"':
                out.kind = Value::String;
                out.text = string();
                return out;
            case 't':
                expect("true");
                out.kind = Value::Boolean;
                return out;
            case 'f':
                expect("false");
                out.kind = Value::Boolean;
                return out;
            case 'n':
                expect("null");
                return out;
            default:
                return number();
        }
    }

    void digits() {
        if (peek() < '0' || peek() > '9') fail("header: not a number");
        while (peek() >= '0' && peek() <= '9') at_++;
    }

    Value number() {
        Value out;
        out.kind = Value::Number;
        out.integral = true;
        const size_t first = at_;
        if (peek() == '-') at_++;
        if (peek() == '0') {
            at_++;
        } else {
            digits();
        }
        if (peek() == '.') {
            out.integral = false;
            at_++;
            digits();
        }
        if (peek() == 'e' || peek() == 'E') {
            out.integral = false;
            at_++;
            if (peek() == '+' || peek() == '-') at_++;
            digits();
        }
        const char * begin = source_.data() + first;
        const char * end = source_.data() + at_;
        if (out.integral) {
            const auto read = std::from_chars(begin, end, out.integer);
            if (read.ec != std::errc() || read.ptr != end) fail("header: a number out of range");
        } else if (!std::isfinite(std::strtod(std::string(begin, end).c_str(), nullptr))) {
            fail("header: a number out of range");
        }
        return out;
    }

    uint32_t hex4() {
        uint32_t out = 0;
        for (int i = 0; i < 4; i++) {
            const char c = next();
            out <<= 4;
            if (c >= '0' && c <= '9') out |= (uint32_t) (c - '0');
            else if (c >= 'a' && c <= 'f') out |= (uint32_t) (c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') out |= (uint32_t) (c - 'A' + 10);
            else fail("header: a bad \\u escape");
        }
        return out;
    }

    static void append_utf8(std::string & out, uint32_t code) {
        if (code < 0x80) {
            out += (char) code;
        } else if (code < 0x800) {
            out += (char) (0xC0 | (code >> 6));
            out += (char) (0x80 | (code & 0x3F));
        } else if (code < 0x10000) {
            out += (char) (0xE0 | (code >> 12));
            out += (char) (0x80 | ((code >> 6) & 0x3F));
            out += (char) (0x80 | (code & 0x3F));
        } else {
            out += (char) (0xF0 | (code >> 18));
            out += (char) (0x80 | ((code >> 12) & 0x3F));
            out += (char) (0x80 | ((code >> 6) & 0x3F));
            out += (char) (0x80 | (code & 0x3F));
        }
    }

    std::string string() {
        if (next() != '"') fail("header: a string was expected");
        std::string out;
        for (;;) {
            const char c = next();
            if (c == '"') return out;
            if ((unsigned char) c < 0x20) fail("header: a control character in a string");
            if (c != '\\') {
                out += c;
                continue;
            }
            const char escape = next();
            switch (escape) {
                case '"': out += '"'; break;
                case '\\': out += '\\'; break;
                case '/': out += '/'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'n': out += '\n'; break;
                case 'r': out += '\r'; break;
                case 't': out += '\t'; break;
                case 'u': {
                    uint32_t code = hex4();
                    if (code >= 0xDC00 && code <= 0xDFFF) fail("header: a lone surrogate");
                    if (code >= 0xD800 && code <= 0xDBFF) {
                        expect("\\u");
                        const uint32_t low = hex4();
                        if (low < 0xDC00 || low > 0xDFFF) fail("header: a lone surrogate");
                        code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00);
                    }
                    append_utf8(out, code);
                    break;
                }
                default: fail("header: a bad escape");
            }
        }
    }
};

// ---- the stage's input -------------------------------------------------------------------------------------------

struct Input {
    long long total_samples = 0;
    int threads = 0;
    // The options a request sets where the approved configuration gives them; empty or 0 leaves the library's default.
    std::string decoding;
    long long beam_size = 0;
    std::string transcript_mode;
    std::vector<float> samples;
};

std::string read_line(size_t limit) {
    std::string out;
    for (;;) {
        const int c = std::getc(stdin);
        if (c == EOF) fail("stdin: ends inside the header");
        if (c == '\n') return out;
        if (out.size() >= limit) fail("stdin: the header is too long");
        out += (char) c;
    }
}

const Value & required(const Value & object, const char * key, Value::Kind kind) {
    const Value * found = object.member(key);
    if (!found || found->kind != kind) fail(std::string("header: missing or mistyped ") + key);
    return *found;
}

// The approved configuration carries free values only in its scalar maps, so the engine's options are read from
// settings.thresholds. The other settings (method, quantization, device_policy and so on) are the parent's own.
void read_options(const Value & settings, Input & input) {
    if (const Value * language = settings.member("language")) {
        if (language->kind != Value::String || language->text != "ja") fail("settings: the language must be ja");
    }
    const Value * options = settings.member("thresholds");
    if (!options) return;
    if (options->kind != Value::Object) fail("settings: thresholds must be an object");
    auto text = [&](const char * key, std::string & out) {
        if (const Value * found = options->member(key)) {
            if (found->kind != Value::String || found->text.empty()) fail(std::string("settings: mistyped ") + key);
            out = found->text;
        }
    };
    auto count = [&](const char * key, long long most, long long & out) {
        if (const Value * found = options->member(key)) {
            if (found->kind != Value::Number || !found->integral || found->integer < 1 || found->integer > most) {
                fail(std::string("settings: mistyped ") + key);
            }
            out = found->integer;
        }
    };
    text("decoding", input.decoding);
    text("transcript_mode", input.transcript_mode);
    count("beam_size", 64, input.beam_size);
    long long threads = 0;
    count("threads", kMaxThreads, threads);
    input.threads = (int) threads;
}

Input read_input() {
    char magic[10];
    if (std::fread(magic, 1, sizeof magic, stdin) != sizeof magic || std::memcmp(magic, "MCSAUDIO3\n", sizeof magic) != 0) {
        fail("stdin: not the v3 stage input");
    }
    const std::string line = read_line(kMaxHeaderBytes);
    const Value header = Reader(line).document();
    // The header of the asr stage has these five keys and no other.
    if (header.kind != Value::Object || header.keys.size() != 5) fail("header: unexpected keys");
    const Value & protocol = required(header, "protocol", Value::Number);
    if (!protocol.integral || protocol.integer != 3) fail("header: the protocol must be 3");
    if (required(header, "stage", Value::String).text != "asr") fail("header: the stage must be asr");
    if (required(header, "pcm", Value::String).text != "s16le/16000/1") fail("header: unexpected PCM format");
    const Value & total = required(header, "total_samples", Value::Number);
    if (!total.integral || total.integer < 1 || total.integer > kMaxSamples) fail("header: total_samples out of range");

    Input input;
    input.total_samples = total.integer;
    read_options(required(header, "settings", Value::Object), input);

    input.samples.reserve((size_t) input.total_samples);
    unsigned char block[64 * 1024];
    size_t left = (size_t) input.total_samples * 2;
    while (left > 0) {
        const size_t want = std::min(left, sizeof block);
        if (std::fread(block, 1, want, stdin) != want) fail("stdin: the audio is shorter than total_samples");
        for (size_t i = 0; i < want; i += 2) {
            const uint16_t raw = (uint16_t) (block[i] | (block[i + 1] << 8));
            input.samples.push_back((float) (int16_t) raw / 32768.0f);
        }
        left -= want;
    }
    if (std::getc(stdin) != EOF || std::ferror(stdin)) fail("stdin: the audio is longer than total_samples");
    return input;
}

// ---- recognition -------------------------------------------------------------------------------------------------

struct Row {
    long long start;
    long long end;
    std::string text;
};

void log_to_stderr(speech_log_level level, const char * text, void *) {
    if (level >= SPEECH_LOG_WARN) std::fputs(text, stderr);
}

void check(speech_status status, const char * step) {
    if (status == SPEECH_OK) return;
    const char * name = speech_status_name(status);
    const char * option = speech_last_error_option();
    fail(std::string(step) + ": " + (name ? name : "unknown status") + ": " + speech_last_error() + " (input " +
         (option ? option : "-") + ")");
}

// Whether the text holds anything Python's str.strip() would keep.
bool visible(const std::string & text) {
    for (size_t i = 0; i < text.size();) {
        const unsigned char lead = (unsigned char) text[i];
        const size_t size = lead < 0x80 ? 1 : lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : 2;
        uint32_t code = size == 1 ? lead : lead & (0xFF >> (size + 1));
        for (size_t k = 1; k < size && i + k < text.size(); k++) code = (code << 6) | ((unsigned char) text[i + k] & 0x3F);
        i += size;
        const bool space = (code >= 0x09 && code <= 0x0D) || (code >= 0x1C && code <= 0x20) || code == 0x85 ||
                           code == 0xA0 || code == 0x1680 || (code >= 0x2000 && code <= 0x200A) || code == 0x2028 ||
                           code == 0x2029 || code == 0x202F || code == 0x205F || code == 0x3000;
        if (!space) return true;
    }
    return false;
}

// The result's segments as rows of samples: inside the audio, in order and apart. A segment that has no length left
// once the one before it is kept gives its text to that row.
std::vector<Row> rows_of(const speech_result * result, long long total) {
    std::vector<Row> rows;
    std::string pending;
    long long previous = 0;
    const size_t count = speech_result_segment_count(result);
    for (size_t i = 0; i < count; i++) {
        double from = 0, to = 0;
        const char * text = nullptr;
        check(speech_result_segment(result, i, &from, &to, &text), "speech_result_segment");
        if (!std::isfinite(from) || !std::isfinite(to)) fail("a segment time is not finite");
        const long long start = std::max(std::clamp(std::llround(from * kSampleRate), 0LL, total), previous);
        const long long end = std::clamp(std::llround(to * kSampleRate), 0LL, total);
        pending += text;
        if (!visible(pending)) continue;
        if (end > start) {
            rows.push_back({start, end, pending});
            previous = end;
        } else if (!rows.empty()) {
            rows.back().text += pending;
        } else {
            continue;  // no row yet: the text goes into the next one
        }
        pending.clear();
    }
    if (visible(pending)) {
        if (rows.empty()) fail("no segment of the text has a usable time");
        rows.back().text += pending;
    }
    // A text without segments would be lost, and times are not made up for it.
    const char * whole = speech_result_text(result);
    if (count == 0 && whole && visible(whole)) {
        const char * why = speech_result_untimed(result);
        fail(std::string("the result has text but no segment times: ") + (why ? why : "no reason given"));
    }
    return rows;
}

std::vector<Row> recognize(const char * model_path, const Input & input) {
    speech_log_set(log_to_stderr, nullptr);

    speech_load_params * raw_params = nullptr;
    check(speech_load_params_new(&raw_params), "speech_load_params_new");
    const std::unique_ptr<speech_load_params, decltype(&speech_load_params_free)> params(raw_params, speech_load_params_free);
    check(speech_load_params_set_device(params.get(), "cpu"), "speech_load_params_set_device");
    const int cores = std::max(1, (int) std::thread::hardware_concurrency());
    const int threads = std::min(input.threads > 0 ? input.threads : kDefaultThreads, cores);
    check(speech_load_params_set_threads(params.get(), threads), "speech_load_params_set_threads");

    speech_model * raw_model = nullptr;
    check(speech_model_load(model_path, params.get(), &raw_model), "speech_model_load");
    const std::unique_ptr<speech_model, decltype(&speech_model_free)> model(raw_model, speech_model_free);

    speech_request * raw_request = nullptr;
    check(speech_request_new(model.get(), &raw_request), "speech_request_new");
    const std::unique_ptr<speech_request, decltype(&speech_request_free)> request(raw_request, speech_request_free);
    check(speech_request_set_audio(request.get(), input.samples.data(), input.samples.size(), kSampleRate),
          "speech_request_set_audio");
    check(speech_request_set_string(request.get(), SPEECH_OPT_LANGUAGE, "ja"), "set language");
    check(speech_request_set_bool(request.get(), SPEECH_OPT_TIMESTAMPS, 1), "set timestamps");
    if (!input.decoding.empty()) {
        check(speech_request_set_string(request.get(), SPEECH_OPT_DECODING, input.decoding.c_str()), "set decoding");
    }
    if (input.beam_size > 0) {
        check(speech_request_set_int(request.get(), SPEECH_OPT_BEAM_SIZE, input.beam_size), "set beam_size");
    }
    if (!input.transcript_mode.empty()) {
        check(speech_request_set_string(request.get(), SPEECH_OPT_TRANSCRIPT_MODE, input.transcript_mode.c_str()),
              "set transcript_mode");
    }
    check(speech_transcribe(request.get()), "speech_transcribe");
    const speech_result * result = speech_request_result(request.get());
    if (!result) fail("the request has no result");
    return rows_of(result, input.total_samples);
}

// ---- output ------------------------------------------------------------------------------------------------------

std::string quoted(const std::string & text) {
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

std::string json_of(const std::vector<Row> & rows) {
    std::string out = "[";
    for (size_t n = 0; n < rows.size(); n++) {
        out += std::string(n ? "," : "") + "{\"n\":" + std::to_string(n) + ",\"start_sample\":" + std::to_string(rows[n].start) +
               ",\"end_sample\":" + std::to_string(rows[n].end) + ",\"text\":" + quoted(rows[n].text) + "}";
    }
    return out + "]\n";
}

void write_all(int fd, const std::string & data) {
    size_t done = 0;
    while (done < data.size()) {
        const ssize_t wrote = write(fd, data.data() + done, data.size() - done);
        if (wrote < 0 && errno == EINTR) continue;
        if (wrote <= 0) fail("stdout: cannot write");
        done += (size_t) wrote;
    }
}

}  // namespace

int main(int argc, char ** argv) {
    if (argc != 6 || std::strcmp(argv[2], "--protocol") != 0 || std::strcmp(argv[3], "3") != 0 ||
        std::strcmp(argv[4], "--stage") != 0 || std::strcmp(argv[5], "asr") != 0) {
        std::fputs("usage: chibi_asr_engine <model.gguf> --protocol 3 --stage asr\n", stderr);
        return 2;
    }
    // Only the result goes to stdout: whatever a library prints there goes to stderr instead.
    const int result_fd = dup(STDOUT_FILENO);
    if (result_fd < 0 || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) return 1;
    try {
        const Input input = read_input();
        write_all(result_fd, json_of(recognize(argv[1], input)));
        return 0;
    } catch (const std::exception & error) {
        std::fprintf(stderr, "chibi_asr_engine: %s\n", error.what());
        return 1;
    }
}
