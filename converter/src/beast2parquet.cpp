// beast2parquet: convert a recorded Mode-S Beast byte stream into a set of
// normalized Parquet tables (one file per table), ready to load into
// PostgreSQL with db/load_parquet.py or to query directly with
// pandas / pyarrow / DuckDB.
//
//   beast2parquet IN.dat|- -o OUTDIR [options]
//
// The Beast framing, the 12 MHz counter unwrapping and the Mode S / ADS-B
// decoder are IE 421 Group 19's (github.com/ryan-air/IE421-G19-ADSB, core/):
// adsb::ingest::BeastImporter and adsb::modes::decode / cpr_*. This file adds
// what turns their per-frame decode into a historical database:
//   * per-aircraft CPR state, so airborne and surface positions become
//     latitude / longitude (global even/odd pairing, then local decoding from
//     the aircraft's last position, with a speed sanity check);
//   * Address/Parity filtering (DF0/4/5/16/20/21 are kept only for aircraft
//     confirmed by a CRC-checked frame in the last 60 s);
//   * one table per message kind, all keyed by msg_id, so nothing common to
//     every message (time, address, signal) is stored twice;
//   * an aircraft table with one row per 24-bit address.
//
// Schema: see ../../db/schema.sql (the Parquet columns match it one to one).
// Options, safe output, --stats-json schema and exit codes: ../../docs/converter.md

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <csignal>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <limits>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

#include <unistd.h>

#include "adsb/ingest/beast_import.hpp"
#include "adsb/modes/cpr.hpp"
#include "adsb/modes/decoder.hpp"
#include "parquet_table.hpp"
#include "util.hpp"

namespace fs = std::filesystem;
using adsb::modes::CprFrame;
using adsb::modes::DecodedMsg;
using adsb::modes::DecodeStatus;
using adsb::modes::LatLon;
using b2p::ParquetTable;
using namespace b2p;  // util.hpp helpers

namespace {

// ---------------------------------------------------------------------------
// Options
// ---------------------------------------------------------------------------

#ifndef B2P_VERSION
#error "B2P_VERSION is defined by converter/CMakeLists.txt (project VERSION)"
#endif

enum class StartSource { kNone, kOption, kFileName };

struct Options {
  std::string in;
  std::string out_dir;
  std::string stats_json;          // --stats-json FILE ("" = none)
  bool force = false;              // replace the tables of an OUTDIR that has some
  bool have_start = false;
  StartSource start_source = StartSource::kNone;
  std::int64_t start_ns = 0;       // UTC ns of the first frame of the input
  double utc_offset_h = -6.0;      // for a start time read from the file name
  bool have_receiver = false;
  LatLon receiver{};
  double from_h = 0.0;
  double hours = -1.0;
  std::uint64_t id_offset = 0;
  std::int64_t rows_per_group = 1'000'000;
  bool fix_single_bit = false;
  bool keep_raw = false;
  bool keep_ticks = false;
  std::string ap_state;
  std::int64_t max_clock_error_ns = 0;  // with ap_state; 0 = never re-anchor
  std::uint64_t ap_window_ns = 60'000'000'000ULL;
};

[[noreturn]] void usage(int code) {
  std::fprintf(code ? stderr : stdout,
               "usage: beast2parquet IN|- -o OUTDIR [options]\n"
               "  IN                   Beast byte stream (e.g. 20261119093600_beast_binary.dat);\n"
               "                       '-' reads stdin:  tar -xOjf capture.tar.bz2 | beast2parquet - ...\n"
               "  -o, --out DIR        output directory (created); one .parquet file per table.\n"
               "                       Tables are written to a temporary directory and moved into\n"
               "                       DIR only when the conversion succeeds\n"
               "  --force              replace the tables of a DIR that already holds .parquet files\n"
               "                       (without it, such a DIR is refused)\n"
               "  --stats-json FILE    also write every number of the summary to FILE as JSON\n"
               "  --start TIME         UTC time of the first frame, ISO 8601 with a zone, e.g.\n"
               "                       2026-11-19T09:36:00-06:00 or 2026-11-19T15:36:00.25Z.\n"
               "                       Default: read YYYYMMDDhhmmss from the input file name as\n"
               "                       local time at --utc-offset; with neither, times count from\n"
               "                       1970-01-01 (i.e. seconds since the first frame).\n"
               "  --utc-offset H       offset of the file-name time from UTC (default -6, US Central\n"
               "                       standard time)\n"
               "  --receiver LAT,LON   receiver position (default: estimated from the first globally\n"
               "                       decoded airborne positions; only used for surface positions)\n"
               "  --from H             skip the first H hours of the input\n"
               "  --hours H            convert only H hours (from --from)\n"
               "  --id-offset N        first msg_id is N+1 (to load several captures into one DB)\n"
               "  --ap-state FILE      share receiver clock and address confirmations across adjacent files\n"
               "  --max-clock-error S  with --ap-state: if the clock carried over from the previous file is more\n"
               "                       than S seconds away from --start, go by --start (default 0: never)\n"
               "  --rows-per-group N   Parquet row group size (default 1000000, minimum 1000)\n"
               "  --fix-single-bit     repair DF17/18 frames one bit away from a valid CRC\n"
               "  --raw                also store each frame's raw bytes (messages.raw). Off by\n"
               "                       default: everything in them is already decoded elsewhere\n"
               "  --ticks              also store the receiver's raw 12 MHz counter (messages.ticks).\n"
               "                       Off by default: t already carries it to the nanosecond\n"
               "                       (t = start + counter / 12 MHz); useful for multilateration\n"
               "                       across receivers or after counter resets\n"
               "  --version            print the version and exit\n"
               "  -h, --help           print this help and exit\n"
               "exit status: 0 success, 1 error, 128+N interrupted by signal N (see docs/converter.md)\n");
  std::exit(code);
}

[[noreturn]] void bad_value(const char* flag, const char* s, const char* why) {
  std::fprintf(stderr, "beast2parquet: bad value for %s: %s (%s)\n", flag, s, why);
  std::exit(1);
}

double num(const char* s, const char* flag) {
  char* end = nullptr;
  const double v = std::strtod(s, &end);
  if (end == s || *end != '\0' || !std::isfinite(v)) bad_value(flag, s, "not a number");
  return v;
}

// A whole number in [lo, 2^62]. Read as a double, so "1e6" is accepted, as before.
std::uint64_t whole(const char* s, const char* flag, double lo) {
  const double v = num(s, flag);
  if (v < lo || v > 4.6e18 || v != std::floor(v)) bad_value(flag, s, lo > 0 ? "need a whole number >= 1" : "need a whole number >= 0");
  return static_cast<std::uint64_t>(v);
}

// Hours to ns, saturating: --hours 1e30 means "everything".
std::uint64_t hours_to_ns(double h) {
  return h * 3.6e12 >= 1.8e19 ? std::numeric_limits<std::uint64_t>::max() : static_cast<std::uint64_t>(h * 3.6e12);
}

Options parse_args(int argc, char** argv) {
  Options o;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    auto next = [&]() -> const char* {
      if (i + 1 >= argc) usage(1);
      return argv[++i];
    };
    if (a == "-h" || a == "--help") usage(0);
    else if (a == "--version") {
      std::printf("beast2parquet %s\n", B2P_VERSION);
      std::exit(0);
    } else if (a == "-o" || a == "--out") o.out_dir = next();
    else if (a == "--force") o.force = true;
    else if (a == "--stats-json") o.stats_json = next();
    else if (a == "--start") {
      const char* v = next();
      if (!parse_iso(v, o.start_ns)) {
        std::fprintf(stderr, "beast2parquet: --start needs ISO 8601 with Z or +hh:mm: %s\n", v);
        std::exit(1);
      }
      o.have_start = true;
      o.start_source = StartSource::kOption;
    } else if (a == "--utc-offset") o.utc_offset_h = num(next(), "--utc-offset");
    else if (a == "--receiver") {
      const char* v = next();
      if (std::sscanf(v, "%lf,%lf", &o.receiver.lat, &o.receiver.lon) != 2) usage(1);
      o.have_receiver = true;
    } else if (a == "--from") {
      const char* v = next();
      o.from_h = num(v, "--from");
      if (o.from_h < 0) bad_value("--from", v, "need >= 0");
    } else if (a == "--hours") o.hours = num(next(), "--hours");
    else if (a == "--id-offset") o.id_offset = whole(next(), "--id-offset", 0);
    else if (a == "--ap-state") o.ap_state = next();
    else if (a == "--max-clock-error") {
      const char* v = next();
      const double s = num(v, "--max-clock-error");
      if (s < 0 || s > 1e9) bad_value("--max-clock-error", v, "need 0 to 1e9 seconds");
      o.max_clock_error_ns = std::llround(s * 1e9);
    }
    else if (a == "--rows-per-group") o.rows_per_group = static_cast<std::int64_t>(whole(next(), "--rows-per-group", 1));
    else if (a == "--fix-single-bit") o.fix_single_bit = true;
    else if (a == "--raw") o.keep_raw = true;
    else if (a == "--no-raw") o.keep_raw = false;
    else if (a == "--ticks") o.keep_ticks = true;
    else if (!a.empty() && a[0] == '-' && a != "-") {
      std::fprintf(stderr, "beast2parquet: unknown option %s\n", a.c_str());
      usage(1);
    } else if (o.in.empty()) o.in = a;
    else usage(1);
  }
  if (o.in.empty() || o.out_dir.empty()) usage(1);
  if (o.rows_per_group < 1000) o.rows_per_group = 1000;
  if (!o.have_start && o.in != "-" && parse_filename_time(o.in, o.utc_offset_h, o.start_ns)) {
    o.have_start = true;
    o.start_source = StartSource::kFileName;
    std::fprintf(stderr, "beast2parquet: start time %s from the file name (UTC offset %+g h)\n",
                 iso_utc(o.start_ns).c_str(), o.utc_offset_h);
  }
  if (!o.have_start) {
    std::fprintf(stderr, "beast2parquet: no start time; timestamps count from 1970-01-01T00:00:00Z\n");
  }
  return o;
}

// ---------------------------------------------------------------------------
// Tables. Column indices are spelled out once per table; db/schema.sql has the
// same columns in the same order.
// ---------------------------------------------------------------------------

using arrow::field;

namespace col {
enum Msg { kMsgId, kT, kTicks, kIcao, kDf, kTc, kSignal, kCorrected, kRaw };
enum Ident { kIdMsg, kIdCallsign, kIdCategory };
enum Air { kAirMsg, kAirAlt, kAirAltGnss, kAirOdd, kAirCprLat, kAirCprLon, kAirLat, kAirLon, kAirMethod, kAirNic, kAirNicB };
enum Surf { kSfMsg, kSfGs, kSfTrack, kSfOdd, kSfCprLat, kSfCprLon, kSfLat, kSfLon, kSfMethod };
enum Vel { kVMsg, kVSub, kVGs, kVTrack, kVAs, kVAsTrue, kVHdg, kVVr, kVVrGnss, kVGnssBaro };
enum AltR { kArMsg, kArAlt, kArGround, kArFs };
enum IdR { kIrMsg, kIrSquawk, kIrGround, kIrFs };
enum AllCall { kAcMsg, kAcCa };
enum Emerg { kEmMsg, kEmSquawk, kEmState };
enum OpSt { kOsMsg, kOsSurface, kOsVersion, kOsNacp, kOsSil, kOsSilSample, kOsGva, kOsNicBaro, kOsNicA, kOsTrueNorth };
enum Tgt { kTgMsg, kTgSelAlt, kTgAltFms, kTgBaro, kTgSelHdg, kTgAp, kTgVnav, kTgAltHold, kTgApp, kTgLnav, kTgTcas, kTgNacp, kTgSil };
enum CommB { kCbMsg, kCbBds, kCbCand, kCbCallsign, kCbMcpAlt, kCbFmsAlt, kCbBaro, kCbRoll, kCbTrueTrack, kCbGs, kCbTrackRate, kCbTas, kCbMagHdg, kCbIas, kCbMach, kCbBaroVr, kCbInVr };
enum ModeAC { kMaMsg, kMaCode };
enum Aircraft { kAfIcao, kAfHex, kAfFirst, kAfLast, kAfMsgs, kAfPos, kAfCallsign, kAfCategory, kAfVersion, kAfNonIcao };
}  // namespace col

struct Tables {
  std::unique_ptr<ParquetTable> messages, identification, airborne_position, surface_position, velocity,
      altitude_reply, identity_reply, all_call, emergency_status, operational_status, target_state, comm_b,
      mode_ac, aircraft;

  Tables(const std::string& dir, std::int64_t g) {
    auto ts = arrow::timestamp(arrow::TimeUnit::NANO, "UTC");
    auto P = [&](const char* name, std::vector<std::shared_ptr<arrow::Field>> f) {
      return std::make_unique<ParquetTable>((fs::path(dir) / (std::string(name) + ".parquet")).string(),
                                            arrow::schema(std::move(f)), g);
    };
    auto id = [] { return field("msg_id", arrow::uint64(), false); };
    messages = P("messages", {id(), field("t", ts, false), field("ticks", arrow::int64()),
                              field("icao", arrow::int32()), field("df", arrow::int16()),
                              field("tc", arrow::int16()), field("signal", arrow::uint8(), false),
                              field("corrected", arrow::boolean(), false), field("raw", arrow::binary())});
    identification = P("identification", {id(), field("callsign", arrow::utf8()), field("category", arrow::utf8())});
    airborne_position = P("airborne_position",
                          {id(), field("alt_ft", arrow::int32()), field("alt_gnss", arrow::boolean(), false),
                           field("cpr_odd", arrow::boolean(), false), field("cpr_lat", arrow::int32(), false),
                           field("cpr_lon", arrow::int32(), false), field("lat", arrow::float64()),
                           field("lon", arrow::float64()), field("pos_method", arrow::utf8(), false),
                           field("nic", arrow::int16()), field("nic_b", arrow::boolean(), false)});
    surface_position = P("surface_position",
                         {id(), field("gs_kt", arrow::float32()), field("track_deg", arrow::float32()),
                          field("cpr_odd", arrow::boolean(), false), field("cpr_lat", arrow::int32(), false),
                          field("cpr_lon", arrow::int32(), false), field("lat", arrow::float64()),
                          field("lon", arrow::float64()), field("pos_method", arrow::utf8(), false)});
    velocity = P("velocity", {id(), field("subtype", arrow::int16(), false), field("gs_kt", arrow::float32()),
                              field("track_deg", arrow::float32()), field("airspeed_kt", arrow::float32()),
                              field("airspeed_true", arrow::boolean()), field("heading_deg", arrow::float32()),
                              field("vrate_fpm", arrow::int32()), field("vrate_gnss", arrow::boolean()),
                              field("gnss_baro_diff_ft", arrow::int32())});
    altitude_reply = P("altitude_reply", {id(), field("alt_ft", arrow::int32()), field("on_ground", arrow::boolean()),
                                          field("flight_status", arrow::int16(), false)});
    identity_reply = P("identity_reply", {id(), field("squawk", arrow::utf8()), field("on_ground", arrow::boolean()),
                                          field("flight_status", arrow::int16(), false)});
    all_call = P("all_call", {id(), field("capability", arrow::int16(), false)});
    emergency_status = P("emergency_status", {id(), field("squawk", arrow::utf8()), field("emergency", arrow::int16())});
    operational_status =
        P("operational_status", {id(), field("surface", arrow::boolean(), false), field("version", arrow::int16(), false),
                                 field("nac_p", arrow::int16()), field("sil", arrow::int16()),
                                 field("sil_per_sample", arrow::boolean()), field("gva", arrow::int16()),
                                 field("nic_baro", arrow::boolean()), field("nic_supplement_a", arrow::boolean()),
                                 field("heading_true_north", arrow::boolean())});
    target_state = P("target_state",
                     {id(), field("selected_alt_ft", arrow::int32()), field("alt_from_fms", arrow::boolean()),
                      field("baro_setting_hpa", arrow::float32()), field("selected_heading_deg", arrow::float32()),
                      field("autopilot", arrow::boolean()), field("vnav", arrow::boolean()),
                      field("altitude_hold", arrow::boolean()), field("approach", arrow::boolean()),
                      field("lnav", arrow::boolean()), field("tcas_operational", arrow::boolean(), false),
                      field("nac_p", arrow::int16(), false), field("sil", arrow::int16(), false)});
    comm_b = P("comm_b", {id(), field("bds", arrow::utf8()), field("candidates", arrow::int32(), false),
                          field("callsign", arrow::utf8()), field("mcp_alt_ft", arrow::int32()),
                          field("fms_alt_ft", arrow::int32()), field("baro_setting_hpa", arrow::float32()),
                          field("roll_deg", arrow::float32()), field("true_track_deg", arrow::float32()),
                          field("gs_kt", arrow::float32()), field("track_rate_deg_s", arrow::float32()),
                          field("tas_kt", arrow::float32()), field("mag_heading_deg", arrow::float32()),
                          field("ias_kt", arrow::float32()), field("mach", arrow::float32()),
                          field("baro_vrate_fpm", arrow::int32()), field("inertial_vrate_fpm", arrow::int32())});
    mode_ac = P("mode_ac", {id(), field("code", arrow::utf8(), false)});
    aircraft = P("aircraft", {field("icao", arrow::int32(), false), field("icao_hex", arrow::utf8(), false),
                              field("first_seen", ts, false), field("last_seen", ts, false),
                              field("n_messages", arrow::int64(), false), field("n_positions", arrow::int64(), false),
                              field("callsign", arrow::utf8()), field("category", arrow::utf8()),
                              field("adsb_version", arrow::int16()), field("non_icao", arrow::boolean(), false)});
  }

  std::vector<ParquetTable*> all() {
    return {messages.get(), identification.get(), airborne_position.get(), surface_position.get(),
            velocity.get(), altitude_reply.get(), identity_reply.get(), all_call.get(),
            emergency_status.get(), operational_status.get(), target_state.get(), comm_b.get(),
            mode_ac.get(), aircraft.get()};
  }
};

// ---------------------------------------------------------------------------
// Per-aircraft state
// ---------------------------------------------------------------------------

struct CprSlot {
  CprFrame f;
  std::uint64_t t = 0;
  bool valid = false;
};

struct Aircraft {
  std::int64_t first_seen = 0, last_seen = 0;
  std::int64_t n_messages = 0, n_positions = 0;
  std::uint64_t last_confirmed_rx = 0;  // last CRC-checked frame (for Address/Parity)
  bool confirmed = false;
  bool non_icao = false;
  std::string callsign;
  std::string category;
  int version = -1;
  // CPR
  CprSlot air_even, air_odd, sfc_even, sfc_odd;
  LatLon pos{};
  std::uint64_t pos_t = 0;
  bool has_pos = false;
  bool pos_surface = false;
};

// ---------------------------------------------------------------------------
// Converter
// ---------------------------------------------------------------------------

struct Stats {
  std::uint64_t frames = 0, written = 0, bad_crc = 0, bad_len = 0, unknown_df = 0, ap_unconfirmed = 0;
  std::uint64_t air_pos = 0, air_global = 0, air_local = 0, air_none = 0, air_rejected = 0;
  std::uint64_t sfc_pos = 0, sfc_located = 0;
};

class Converter {
 public:
  Converter(const Options& o, Tables& t) : o_(o), t_(t) {
    if (o.have_receiver) {
      receiver_ = o.receiver;
      have_receiver_ = true;
    }
    if (!o.ap_state.empty() && fs::exists(o.ap_state)) {
      std::ifstream state(o.ap_state);
      std::string header;
      std::getline(state, header);
      std::istringstream clock(header);
      std::uint32_t icao;
      std::uint64_t tick;
      if (!(clock >> previous_tick_) || previous_tick_ >= counter_modulus)
        throw std::runtime_error("invalid address confirmation state: " + o.ap_state);
      // Older state files contain only the raw tick on the first line.
      clock >> std::ws;
      if (!clock.eof()) {
        if (!(clock >> extended_tick_ >> utc_origin_ns_) || extended_tick_ < previous_tick_)
          throw std::runtime_error("invalid receiver clock state: " + o.ap_state);
        clock >> std::ws;
        if (!clock.eof()) throw std::runtime_error("invalid receiver clock state: " + o.ap_state);
        have_clock_ = true;
      }
      have_previous_tick_ = true;
      while (state >> icao) {
        if (!(state >> tick) || icao > 0xffffff || tick >= counter_modulus)
          throw std::runtime_error("invalid address confirmation state: " + o.ap_state);
        recent_[icao] = tick;
      }
      if (!state.eof() || state.bad())
        throw std::runtime_error("could not read address confirmation state: " + o.ap_state);
    }
  }

  void on_record(const adsb::record::Record& r, std::uint64_t first_rx_ns) {
    ++s_.frames;
    std::int64_t t_ns = o_.start_ns + static_cast<std::int64_t>(r.rx_ns - first_rx_ns);
    std::uint64_t rx_ns = r.rx_ns;
    if (!o_.ap_state.empty()) {
      rx_ns = advance_clock(r.radio_ts, t_ns);
      if (!clock_checked_) check_clock(rx_ns, t_ns);
      t_ns = utc_origin_ns_ + static_cast<std::int64_t>(rx_ns);
    }

    if (r.type == '1') {  // Mode A/C: no address
      const std::uint64_t id = next_id();
      write_message(id, t_ns, r, nullptr, false);
      t_.mode_ac->u64(col::kMaMsg, id);
      t_.mode_ac->str(col::kMaCode, squawk_str(static_cast<std::uint16_t>((r.payload[0] << 8) | r.payload[1])));
      t_.mode_ac->end_row();
      return;
    }

    DecodedMsg m;
    adsb::modes::DecodeOptions dopt;
    dopt.fix_single_bit = o_.fix_single_bit;
    const DecodeStatus st = adsb::modes::decode(r.payload, r.len, m, dopt);
    switch (st) {
      case DecodeStatus::kBadCrc: ++s_.bad_crc; return;
      case DecodeStatus::kBadLength: ++s_.bad_len; return;
      case DecodeStatus::kUnknownFormat: ++s_.unknown_df; return;
      default: break;
    }
    const bool ap = st == DecodeStatus::kAddressParity;
    Aircraft* ac = nullptr;
    if (ap) {
      const auto it = ac_.find(m.icao);
      const bool confirmed_here = it != ac_.end() && it->second.confirmed &&
                                  rx_ns - it->second.last_confirmed_rx <= o_.ap_window_ns;
      const auto recent = recent_.find(m.icao);
      const bool confirmed_before = recent != recent_.end() &&
                                    tick_age(previous_tick_, recent->second) <= confirmation_ticks();
      if (o_.ap_state.empty() ? !confirmed_here : !confirmed_before) {
        ++s_.ap_unconfirmed;
        return;
      }
      ac = &ac_[m.icao];
    } else {
      if (!o_.ap_state.empty()) recent_[m.icao] = previous_tick_;
      ac = &ac_[m.icao];
      ac->confirmed = true;
      ac->last_confirmed_rx = rx_ns;
      if (m.non_icao_address) ac->non_icao = true;
    }
    if (ac->n_messages == 0) ac->first_seen = t_ns;
    ac->last_seen = t_ns;
    ++ac->n_messages;

    const std::uint64_t id = next_id();
    write_message(id, t_ns, r, &m, m.corrected_bit >= 0);

    switch (m.df) {
      case 0: case 4: case 16: case 20:
        t_.altitude_reply->u64(col::kArMsg, id);
        if (m.has(adsb::modes::kFieldAltitude)) t_.altitude_reply->i32(col::kArAlt, m.altitude_ft);
        else t_.altitude_reply->null(col::kArAlt);
        if (m.has(adsb::modes::kFieldAirGround)) t_.altitude_reply->b(col::kArGround, m.on_ground);
        else t_.altitude_reply->null(col::kArGround);
        t_.altitude_reply->i16(col::kArFs, m.ca);
        t_.altitude_reply->end_row();
        if (m.df == 20) write_comm_b(id, m);
        break;
      case 5: case 21:
        t_.identity_reply->u64(col::kIrMsg, id);
        if (m.has(adsb::modes::kFieldSquawk)) t_.identity_reply->str(col::kIrSquawk, squawk_str(m.squawk));
        else t_.identity_reply->null(col::kIrSquawk);
        if (m.has(adsb::modes::kFieldAirGround)) t_.identity_reply->b(col::kIrGround, m.on_ground);
        else t_.identity_reply->null(col::kIrGround);
        t_.identity_reply->i16(col::kIrFs, m.ca);
        t_.identity_reply->end_row();
        if (m.df == 21) write_comm_b(id, m);
        break;
      case 11:
        t_.all_call->u64(col::kAcMsg, id);
        t_.all_call->i16(col::kAcCa, m.ca);
        t_.all_call->end_row();
        break;
      case 17: case 18:
        write_adsb(id, rx_ns, m, *ac);
        break;
      default:
        break;  // DF24 Comm-D: address only, kept in messages
    }
  }

  void finish() {
    std::vector<std::uint32_t> keys;
    keys.reserve(ac_.size());
    for (auto& [k, v] : ac_)
      if (v.n_messages > 0) keys.push_back(k);
    std::sort(keys.begin(), keys.end());
    auto& T = *t_.aircraft;
    for (std::uint32_t k : keys) {
      const Aircraft& a = ac_[k];
      T.i32(col::kAfIcao, static_cast<std::int32_t>(k));
      T.str(col::kAfHex, hex6(k));
      T.ts(col::kAfFirst, a.first_seen);
      T.ts(col::kAfLast, a.last_seen);
      T.i64(col::kAfMsgs, a.n_messages);
      T.i64(col::kAfPos, a.n_positions);
      if (a.callsign.empty()) T.null(col::kAfCallsign); else T.str(col::kAfCallsign, a.callsign);
      if (a.category.empty()) T.null(col::kAfCategory); else T.str(col::kAfCategory, a.category);
      if (a.version < 0) T.null(col::kAfVersion); else T.i16(col::kAfVersion, static_cast<std::int16_t>(a.version));
      T.b(col::kAfNonIcao, a.non_icao);
      T.end_row();
    }
  }

  const Stats& stats() const { return s_; }
  bool have_receiver() const { return have_receiver_; }
  LatLon receiver() const { return receiver_; }
  bool receiver_estimated() const { return have_receiver_ && !o_.have_receiver; }
  std::uint64_t last_id() const { return id_; }
  std::int64_t clock_correction_ns() const { return clock_correction_ns_; }

  void save_ap_state() const {
    if (o_.ap_state.empty() || !have_previous_tick_) return;
    const auto temporary = o_.ap_state + ".tmp";
    std::ofstream state(temporary);
    state << previous_tick_ << ' ' << extended_tick_ << ' ' << utc_origin_ns_ << '\n';
    for (const auto& [icao, tick] : recent_) {
      if (tick_age(previous_tick_, tick) <= confirmation_ticks()) state << icao << ' ' << tick << '\n';
    }
    state.close();
    if (!state) throw std::runtime_error("could not write address confirmation state: " + temporary);
    fs::rename(temporary, o_.ap_state);
  }

 private:
  using BeastImporter = adsb::ingest::BeastImporter;
  static constexpr std::uint64_t counter_modulus = BeastImporter::kCounterModulus;
  static constexpr std::uint64_t ticks_per_second = BeastImporter::kTicksPerSecond;
  static std::uint64_t tick_age(std::uint64_t now, std::uint64_t then) {
    return (now - then) & (counter_modulus - 1);
  }
  std::uint64_t confirmation_ticks() const { return o_.ap_window_ns * 3 / 250; }
  std::unordered_map<std::uint32_t, std::uint64_t> recent_;
  std::uint64_t previous_tick_ = 0;
  std::uint64_t extended_tick_ = 0;
  std::int64_t utc_origin_ns_ = 0;
  bool have_previous_tick_ = false;
  bool have_clock_ = false;
  bool clock_checked_ = false;
  std::int64_t clock_correction_ns_ = 0;

  // At the first frame of a file: the carried clock drifts with the receiver's
  // crystal, and falls behind for good when the counter restarts while the
  // connection stays open (the length of that outage is unknown). `arrival_ns`,
  // from --start, has neither error, only the network's delay.
  void check_clock(std::uint64_t rx_ns, std::int64_t arrival_ns) {
    clock_checked_ = true;
    const std::int64_t error = arrival_ns - (utc_origin_ns_ + static_cast<std::int64_t>(rx_ns));
    if (o_.max_clock_error_ns == 0 || std::llabs(error) <= o_.max_clock_error_ns) return;
    utc_origin_ns_ += error;
    clock_correction_ns_ = error;
  }

  std::uint64_t advance_clock(std::uint64_t tick, std::int64_t fallback_utc_ns) {
    constexpr adsb::ingest::BeastImportConfig config{};
    const bool backwards = have_previous_tick_ && tick < previous_tick_;
    const bool wrap = backwards && previous_tick_ >= counter_modulus - 60 * ticks_per_second &&
                      tick < 60 * ticks_per_second;
    const auto backward_ns = backwards ? BeastImporter::ticks_to_ns(previous_tick_ - tick) : 0;
    const bool reset = backwards && !wrap && backward_ns > config.reorder_ns;
    if (reset) recent_.clear();

    if (!have_clock_) {
      extended_tick_ = tick;
      utc_origin_ns_ = fallback_utc_ns - static_cast<std::int64_t>(BeastImporter::ticks_to_ns(tick));
      have_clock_ = true;
    } else if (reset) {
      extended_tick_ += (config.reset_gap_ns * 3 + 249) / 250;
    } else if (backwards && !wrap) {
      return BeastImporter::ticks_to_ns(extended_tick_);
    } else {
      extended_tick_ += tick_age(tick, previous_tick_);
    }
    previous_tick_ = tick;
    have_previous_tick_ = true;
    return BeastImporter::ticks_to_ns(extended_tick_);
  }
  std::uint64_t next_id() {
    ++s_.written;
    return o_.id_offset + (++id_);
  }

  // Frame length (56 / 112 bit) and whether the address came from parity are
  // not stored: both follow from df (see db/schema.sql).
  void write_message(std::uint64_t id, std::int64_t t_ns, const adsb::record::Record& r, const DecodedMsg* m,
                     bool corrected) {
    auto& T = *t_.messages;
    T.u64(col::kMsgId, id);
    T.ts(col::kT, t_ns);
    if (o_.keep_ticks) T.i64(col::kTicks, static_cast<std::int64_t>(r.radio_ts)); else T.null(col::kTicks);
    if (m) {
      T.i32(col::kIcao, static_cast<std::int32_t>(m->icao));
      T.i16(col::kDf, m->df);
      if (m->df == 17 || m->df == 18) T.i16(col::kTc, m->tc); else T.null(col::kTc);
    } else {
      T.null(col::kIcao);
      T.null(col::kDf);
      T.null(col::kTc);
    }
    T.u8(col::kSignal, r.signal);
    T.b(col::kCorrected, corrected);
    if (o_.keep_raw) T.bin(col::kRaw, r.payload, r.len); else T.null(col::kRaw);
    T.end_row();
  }

  void write_comm_b(std::uint64_t id, const DecodedMsg& m) {
    if (!m.has(adsb::modes::kFieldCommB)) return;
    const auto& c = m.comm_b;
    using CB = adsb::modes::CommB;
    auto& T = *t_.comm_b;
    T.u64(col::kCbMsg, id);
    if (c.bds) {
      char b[8];
      std::snprintf(b, sizeof b, "%X,%X", c.bds >> 4, c.bds & 0xF);
      T.str(col::kCbBds, b);
    } else {
      T.null(col::kCbBds);
    }
    T.i32(col::kCbCand, c.candidates);
    auto opt_f = [&](int i, std::uint32_t bit, float v) { if (c.valid & bit) T.f32(i, v); else T.null(i); };
    auto opt_i = [&](int i, std::uint32_t bit, std::int32_t v) { if (c.valid & bit) T.i32(i, v); else T.null(i); };
    if (c.valid & CB::kCallsign) T.str(col::kCbCallsign, trim_callsign(c.callsign)); else T.null(col::kCbCallsign);
    opt_i(col::kCbMcpAlt, CB::kMcpAltitude, c.mcp_altitude_ft);
    opt_i(col::kCbFmsAlt, CB::kFmsAltitude, c.fms_altitude_ft);
    opt_f(col::kCbBaro, CB::kBaroSetting, c.baro_setting_hpa);
    opt_f(col::kCbRoll, CB::kRoll, c.roll_deg);
    opt_f(col::kCbTrueTrack, CB::kTrueTrack, c.true_track_deg);
    opt_f(col::kCbGs, CB::kGroundSpeed, c.ground_speed_kt);
    opt_f(col::kCbTrackRate, CB::kTrackRate, c.track_rate_deg_s);
    opt_f(col::kCbTas, CB::kTrueAirspeed, c.true_airspeed_kt);
    opt_f(col::kCbMagHdg, CB::kMagneticHeading, c.magnetic_heading_deg);
    opt_f(col::kCbIas, CB::kIndicatedAirspeed, c.indicated_airspeed_kt);
    opt_f(col::kCbMach, CB::kMach, c.mach);
    opt_i(col::kCbBaroVr, CB::kBaroVerticalRate, c.baro_vertical_rate_fpm);
    opt_i(col::kCbInVr, CB::kInertialVerticalRate, c.inertial_vertical_rate_fpm);
    T.end_row();
  }

  // Accept a new position for `ac` unless it implies an impossible speed from
  // the last accepted one. Generous on purpose: 1500 kt plus 3 NM slack.
  bool plausible(const Aircraft& ac, const LatLon& p, std::uint64_t rx) const {
    if (!ac.has_pos) return true;
    const double dt_h = static_cast<double>(rx - ac.pos_t) / 3.6e12;
    return distance_nm(ac.pos, p) <= 3.0 + 1500.0 * dt_h;
  }

  void accept(Aircraft& ac, const LatLon& p, std::uint64_t rx, bool surface) {
    ac.pos = p;
    ac.pos_t = rx;
    ac.has_pos = true;
    ac.pos_surface = surface;
    ++ac.n_positions;
  }

  void note_for_receiver(const LatLon& p) {
    if (have_receiver_) return;
    est_lat_.push_back(p.lat);
    est_lon_.push_back(p.lon);
    if (est_lat_.size() >= 500) {
      auto med = [](std::vector<double>& v) {
        std::nth_element(v.begin(), v.begin() + static_cast<long>(v.size() / 2), v.end());
        return v[v.size() / 2];
      };
      receiver_ = {med(est_lat_), med(est_lon_)};
      have_receiver_ = true;
      std::fprintf(stderr, "beast2parquet: receiver position estimated as %.3f, %.3f (median of 500 airborne fixes)\n",
                   receiver_.lat, receiver_.lon);
    }
  }

  void write_adsb(std::uint64_t id, std::uint64_t rx, const DecodedMsg& m, Aircraft& ac) {
    using namespace adsb::modes;
    const unsigned tc = m.tc;
    if (tc >= 1 && tc <= 4) {
      auto& T = *t_.identification;
      T.u64(col::kIdMsg, id);
      std::string cs = m.has(kFieldCallsign) ? trim_callsign(m.callsign) : "";
      std::string cat = m.has(kFieldCategory) ? category_str(m.category) : "";
      if (cs.empty()) T.null(col::kIdCallsign); else T.str(col::kIdCallsign, cs);
      if (cat.empty()) T.null(col::kIdCategory); else T.str(col::kIdCategory, cat);
      T.end_row();
      if (!cs.empty()) ac.callsign = cs;
      if (!cat.empty()) ac.category = cat;
    } else if ((tc >= 9 && tc <= 18) || (tc >= 20 && tc <= 22)) {
      write_airborne(id, rx, m, ac);
    } else if (tc >= 5 && tc <= 8) {
      write_surface(id, rx, m, ac);
    } else if (tc == 19) {
      auto& T = *t_.velocity;
      T.u64(col::kVMsg, id);
      T.i16(col::kVSub, m.subtype);
      auto opt_f = [&](int i, Field f, float v) { if (m.has(f)) T.f32(i, v); else T.null(i); };
      opt_f(col::kVGs, kFieldGroundSpeed, m.ground_speed_kt);
      opt_f(col::kVTrack, kFieldTrack, m.track_deg);
      opt_f(col::kVAs, kFieldAirspeed, m.airspeed_kt);
      if (m.has(kFieldAirspeed)) T.b(col::kVAsTrue, m.airspeed_true); else T.null(col::kVAsTrue);
      opt_f(col::kVHdg, kFieldHeading, m.heading_deg);
      if (m.has(kFieldVerticalRate)) {
        T.i32(col::kVVr, m.vertical_rate_fpm);
        T.b(col::kVVrGnss, m.vertical_rate_gnss);
      } else {
        T.null(col::kVVr);
        T.null(col::kVVrGnss);
      }
      if (m.has(kFieldGnssBaroDiff)) T.i32(col::kVGnssBaro, m.gnss_baro_diff_ft); else T.null(col::kVGnssBaro);
      T.end_row();
    } else if (tc == 28) {
      if (!m.has(kFieldSquawk) && !m.has(kFieldEmergency)) return;
      auto& T = *t_.emergency_status;
      T.u64(col::kEmMsg, id);
      if (m.has(kFieldSquawk)) T.str(col::kEmSquawk, squawk_str(m.squawk)); else T.null(col::kEmSquawk);
      if (m.has(kFieldEmergency)) T.i16(col::kEmState, m.emergency); else T.null(col::kEmState);
      T.end_row();
    } else if (tc == 29) {
      if (!m.has(kFieldTargetState)) return;
      const auto& g = m.target;
      auto& T = *t_.target_state;
      T.u64(col::kTgMsg, id);
      if (g.valid & TargetState::kAltitude) {
        T.i32(col::kTgSelAlt, g.selected_altitude_ft);
        T.b(col::kTgAltFms, g.altitude_from_fms);
      } else {
        T.null(col::kTgSelAlt);
        T.null(col::kTgAltFms);
      }
      if (g.valid & TargetState::kBaro) T.f32(col::kTgBaro, g.baro_setting_hpa); else T.null(col::kTgBaro);
      if (g.valid & TargetState::kHeading) T.f32(col::kTgSelHdg, g.selected_heading_deg); else T.null(col::kTgSelHdg);
      if (g.valid & TargetState::kModes) {
        T.b(col::kTgAp, g.autopilot); T.b(col::kTgVnav, g.vnav); T.b(col::kTgAltHold, g.altitude_hold);
        T.b(col::kTgApp, g.approach); T.b(col::kTgLnav, g.lnav);
      } else {
        T.null(col::kTgAp); T.null(col::kTgVnav); T.null(col::kTgAltHold); T.null(col::kTgApp); T.null(col::kTgLnav);
      }
      T.b(col::kTgTcas, g.tcas_operational);
      T.i16(col::kTgNacp, g.nac_p);
      T.i16(col::kTgSil, g.sil);
      T.end_row();
    } else if (tc == 31) {
      if (!m.has(kFieldOpStatus)) return;
      const auto& s = m.op_status;
      ac.version = s.version;
      auto& T = *t_.operational_status;
      T.u64(col::kOsMsg, id);
      T.b(col::kOsSurface, s.surface);
      T.i16(col::kOsVersion, s.version);
      if (s.version >= 1) {
        T.i16(col::kOsNacp, s.nac_p);
        T.i16(col::kOsSil, s.sil);
        if (s.version >= 2) T.b(col::kOsSilSample, s.sil_per_sample); else T.null(col::kOsSilSample);
        if (s.version >= 2 && !s.surface) T.i16(col::kOsGva, s.gva); else T.null(col::kOsGva);
        if (!s.surface) T.b(col::kOsNicBaro, s.nic_baro); else T.null(col::kOsNicBaro);
        T.b(col::kOsNicA, s.nic_supplement_a);
        T.b(col::kOsTrueNorth, s.heading_true_north);
      } else {
        for (int i = col::kOsNacp; i <= col::kOsTrueNorth; ++i) T.null(i);
      }
      T.end_row();
    }
  }

  void write_airborne(std::uint64_t id, std::uint64_t rx, const DecodedMsg& m, Aircraft& ac) {
    using namespace adsb::modes;
    ++s_.air_pos;
    auto& T = *t_.airborne_position;
    T.u64(col::kAirMsg, id);
    if (m.has(kFieldAltitude)) T.i32(col::kAirAlt, m.altitude_ft); else T.null(col::kAirAlt);
    T.b(col::kAirAltGnss, m.altitude_gnss);
    std::optional<LatLon> p;
    const char* method = "none";
    if (m.has(kFieldCpr)) {
      CprSlot& mine = m.cpr.odd ? ac.air_odd : ac.air_even;
      const CprSlot& other = m.cpr.odd ? ac.air_even : ac.air_odd;
      mine = {m.cpr, rx, true};
      constexpr std::uint64_t kPairWindow = 10'000'000'000ULL;  // 10 s
      if (other.valid && rx - other.t <= kPairWindow) {
        const CprFrame& ev = m.cpr.odd ? other.f : m.cpr;
        const CprFrame& od = m.cpr.odd ? m.cpr : other.f;
        p = cpr_global_airborne(ev, od, m.cpr.odd);
        if (p) method = "global";
      }
      constexpr std::uint64_t kLocalWindow = 600'000'000'000ULL;  // 10 min
      if (!p && ac.has_pos && !ac.pos_surface && rx - ac.pos_t <= kLocalWindow) {
        p = cpr_local_airborne(m.cpr, ac.pos);
        method = "local";
      }
      if (p && !plausible(ac, *p, rx)) {
        ++s_.air_rejected;
        p.reset();
        method = "rejected";
        // A rejected global fix may mean the stored position is the bad one:
        // forget it so the next even/odd pair starts afresh.
        ac.has_pos = false;
      }
    }
    if (p) {
      T.f64(col::kAirLat, p->lat);
      T.f64(col::kAirLon, p->lon);
      accept(ac, *p, rx, false);
      if (method[0] == 'g') { ++s_.air_global; note_for_receiver(*p); } else { ++s_.air_local; }
    } else {
      T.null(col::kAirLat);
      T.null(col::kAirLon);
      ++s_.air_none;
    }
    T.b(col::kAirOdd, m.cpr.odd);
    T.i32(col::kAirCprLat, static_cast<std::int32_t>(m.cpr.lat));
    T.i32(col::kAirCprLon, static_cast<std::int32_t>(m.cpr.lon));
    T.str(col::kAirMethod, method);
    const unsigned nic = position_nic(m.tc, ac.version < 0 ? 0u : static_cast<unsigned>(ac.version), false,
                                      m.nic_supplement_b, false);
    if (nic) T.i16(col::kAirNic, static_cast<std::int16_t>(nic)); else T.null(col::kAirNic);
    T.b(col::kAirNicB, m.nic_supplement_b);
    T.end_row();
  }

  void write_surface(std::uint64_t id, std::uint64_t rx, const DecodedMsg& m, Aircraft& ac) {
    using namespace adsb::modes;
    ++s_.sfc_pos;
    auto& T = *t_.surface_position;
    T.u64(col::kSfMsg, id);
    if (m.has(kFieldGroundSpeed)) T.f32(col::kSfGs, m.ground_speed_kt); else T.null(col::kSfGs);
    if (m.has(kFieldTrack)) T.f32(col::kSfTrack, m.track_deg); else T.null(col::kSfTrack);
    std::optional<LatLon> p;
    const char* method = "none";
    if (m.has(kFieldCpr)) {
      CprSlot& mine = m.cpr.odd ? ac.sfc_odd : ac.sfc_even;
      const CprSlot& other = m.cpr.odd ? ac.sfc_even : ac.sfc_odd;
      mine = {m.cpr, rx, true};
      constexpr std::uint64_t kPairWindow = 25'000'000'000ULL;  // surface: 25 s (moving) per DO-260B
      const bool have_ref = ac.has_pos || have_receiver_;
      const LatLon ref = ac.has_pos ? ac.pos : receiver_;
      if (other.valid && rx - other.t <= kPairWindow && have_ref) {
        const CprFrame& ev = m.cpr.odd ? other.f : m.cpr;
        const CprFrame& od = m.cpr.odd ? m.cpr : other.f;
        p = cpr_global_surface(ev, od, m.cpr.odd, ref);
        if (p) method = "global";
      }
      constexpr std::uint64_t kLocalWindow = 600'000'000'000ULL;
      if (!p && ac.has_pos && rx - ac.pos_t <= kLocalWindow) {
        p = cpr_local_surface(m.cpr, ac.pos);
        method = "local";
      }
      if (p && !plausible(ac, *p, rx)) {
        p.reset();
        method = "rejected";
        ac.has_pos = false;
      }
    }
    if (p) {
      T.f64(col::kSfLat, p->lat);
      T.f64(col::kSfLon, p->lon);
      accept(ac, *p, rx, true);
      ++s_.sfc_located;
    } else {
      T.null(col::kSfLat);
      T.null(col::kSfLon);
    }
    T.b(col::kSfOdd, m.cpr.odd);
    T.i32(col::kSfCprLat, static_cast<std::int32_t>(m.cpr.lat));
    T.i32(col::kSfCprLon, static_cast<std::int32_t>(m.cpr.lon));
    T.str(col::kSfMethod, method);
    T.end_row();
  }

  const Options& o_;
  Tables& t_;
  Stats s_{};
  std::uint64_t id_ = 0;
  std::unordered_map<std::uint32_t, Aircraft> ac_;
  bool have_receiver_ = false;
  LatLon receiver_{};
  std::vector<double> est_lat_, est_lon_;
};

// ---------------------------------------------------------------------------
// Safe output: tables are written into a staging directory and moved into
// OUTDIR only after every table has been closed successfully, so a failed,
// interrupted or crashed run never leaves a dataset in OUTDIR that looks
// complete.
// ---------------------------------------------------------------------------

struct Error : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// SIGINT / SIGTERM set this; the read loop polls it between input chunks.
volatile std::sig_atomic_t g_signal = 0;

// A second Ctrl-C kills at once (the default action), leaving only the hidden
// staging directory behind.
extern "C" void on_signal(int sig) {
  g_signal = sig;
  std::signal(sig, SIG_DFL);
}

void install_signal_handlers() {
  struct sigaction sa {};
  sa.sa_handler = on_signal;
  sigemptyset(&sa.sa_mask);
  sa.sa_flags = 0;  // no SA_RESTART: a blocked read from stdin returns at once
  sigaction(SIGINT, &sa, nullptr);
  sigaction(SIGTERM, &sa, nullptr);
}

struct Interrupted {};

void check_interrupt() {
  if (g_signal) throw Interrupted{};
}

class Staging {
 public:
  // Checks OUTDIR and creates the staging directory:
  //  * OUTDIR does not exist: stage in a hidden sibling, .NAME.beast2parquet-partial-PID,
  //    and rename that whole directory to OUTDIR at the end (one atomic step);
  //  * OUTDIR exists: refuse if it holds .parquet files and !force; else stage
  //    in OUTDIR/.beast2parquet-partial-PID (same file system) and move each
  //    table file into OUTDIR at the end (each move atomic, replacing an old
  //    table of the same name).
  Staging(const std::string& out_dir, bool force) {
    const std::string tag = ".beast2parquet-partial-" + std::to_string(::getpid());
    std::error_code ec;
    const fs::path out(out_dir);
    if (fs::exists(out, ec)) {
      if (!fs::is_directory(out, ec)) throw Error(out_dir + " exists and is not a directory");
      final_ = fs::canonical(out, ec);
      if (ec) throw Error("cannot resolve " + out_dir + ": " + ec.message());
      std::vector<std::string> old;
      for (const auto& e : fs::directory_iterator(final_, ec))
        if (e.path().extension() == ".parquet") old.push_back(e.path().filename().string());
      if (ec) throw Error("cannot list " + out_dir + ": " + ec.message());
      if (!old.empty() && !force) {
        std::sort(old.begin(), old.end());
        throw Error(out_dir + " already holds " + std::to_string(old.size()) + " .parquet file(s) (" + old.front() +
                    (old.size() > 1 ? ", ..." : "") + "); use --force to replace them, or choose another -o");
      }
      into_existing_ = true;
      stage_ = final_ / tag;
    } else {
      final_ = fs::absolute(out, ec).lexically_normal();
      if (!final_.has_filename()) final_ = final_.parent_path();  // "out/" -> "out"
      fs::create_directories(final_.parent_path(), ec);
      if (ec) throw Error("cannot create " + final_.parent_path().string() + ": " + ec.message());
      stage_ = final_.parent_path() / ("." + final_.filename().string() + tag);
    }
    fs::remove_all(stage_, ec);  // left by an earlier run that had our PID
    if (!fs::create_directory(stage_, ec) || ec)
      throw Error("cannot create " + stage_.string() + ": " + (ec ? ec.message() : "already exists"));
  }

  Staging(const Staging&) = delete;
  Staging& operator=(const Staging&) = delete;

  ~Staging() {
    if (!committed_) {
      std::error_code ec;
      fs::remove_all(stage_, ec);
    }
  }

  const fs::path& dir() const { return stage_; }

  // Move the finished tables (file names inside dir()) into OUTDIR.
  void commit(const std::vector<std::string>& files) {
    std::error_code ec;
    if (into_existing_) {
      for (const auto& f : files) {
        fs::rename(stage_ / f, final_ / f, ec);
        if (ec) throw Error("cannot move " + f + " into " + final_.string() + ": " + ec.message());
      }
      fs::remove(stage_, ec);
    } else {
      fs::rename(stage_, final_, ec);
      if (ec) throw Error("cannot rename " + stage_.string() + " to " + final_.string() + ": " + ec.message());
    }
    committed_ = true;
  }

 private:
  fs::path final_, stage_;
  bool into_existing_ = false;
  bool committed_ = false;
};

// ---------------------------------------------------------------------------
// Summary: every number of the end-of-run report, printed as text (the
// historical format, parsed by live/pi_ingest.py) and optionally as JSON.
// ---------------------------------------------------------------------------

struct TableInfo {
  std::string name;  // table name = file stem
  std::int64_t rows = 0;
  std::uint64_t bytes = 0;
};

struct Summary {
  std::string run_started_utc;
  double elapsed_s = 0;
  std::uint64_t input_bytes = 0;
  adsb::ingest::BeastImportStats is{};
  adsb::ingest::BeastStats ps{};
  Stats s{};
  bool have_receiver = false, receiver_estimated = false;
  LatLon receiver{};
  std::int64_t clock_correction_ns = 0;  // --max-clock-error
  std::uint64_t last_id = 0;  // ids written: id_offset+1 .. id_offset+last_id
  std::vector<TableInfo> tables;
  std::uint64_t parquet_bytes = 0;

  double traffic_s() const { return static_cast<double>(is.last_written_rx_ns - is.first_written_rx_ns) / 1e9; }
};

// Read `in` to the end (or to --hours), decode, and write every table into
// `dir`. Throws Interrupted on SIGINT/SIGTERM and std::exception on errors.
Summary convert(const Options& o, std::FILE* in, const fs::path& dir) {
  adsb::ingest::BeastImportConfig cfg;
  cfg.from_ns = hours_to_ns(o.from_h);
  if (o.hours > 0) {
    const std::uint64_t span = hours_to_ns(o.hours);
    cfg.until_ns = span > std::numeric_limits<std::uint64_t>::max() - cfg.from_ns
                       ? std::numeric_limits<std::uint64_t>::max()
                       : cfg.from_ns + span;
  }

  Summary sum;
  sum.run_started_utc = iso_utc(static_cast<std::int64_t>(std::time(nullptr)) * 1'000'000'000LL);
  Tables tables(dir.string(), o.rows_per_group);
  Converter conv(o, tables);
  adsb::ingest::BeastImporter imp(cfg);

  const auto t0 = std::chrono::steady_clock::now();
  std::vector<std::uint8_t> buf(8u << 20);
  std::uint64_t bytes = 0, next_report = 1ULL << 30;
  for (;;) {
    const std::size_t n = std::fread(buf.data(), 1, buf.size(), in);
    check_interrupt();
    if (n == 0) {
      if (std::ferror(in)) throw Error("read error on " + (o.in == "-" ? std::string("stdin") : o.in) + ": " + std::strerror(errno));
      break;
    }
    bytes += n;
    imp.feed(buf.data(), n, [&](const adsb::record::Record& r) { conv.on_record(r, imp.stats().first_rx_ns); });
    if (bytes >= next_report) {
      const double el = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      std::fprintf(stderr, "  %.1f GB read, %" PRIu64 " messages, %.0f MB/s\n", bytes / 1e9,
                   conv.stats().written, bytes / 1e6 / el);
      next_report += 1ULL << 30;
    }
    if (imp.done()) break;
  }
  conv.finish();
  for (ParquetTable* t : tables.all()) t->close();
  conv.save_ap_state();
  sum.elapsed_s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();

  sum.input_bytes = bytes;
  sum.is = imp.stats();
  sum.ps = imp.parser_stats();
  sum.s = conv.stats();
  sum.have_receiver = conv.have_receiver();
  sum.receiver_estimated = conv.receiver_estimated();
  sum.receiver = conv.receiver();
  sum.clock_correction_ns = conv.clock_correction_ns();
  sum.last_id = conv.last_id();
  for (ParquetTable* t : tables.all()) {
    std::error_code ec;
    const auto sz = fs::file_size(t->path(), ec);
    if (ec) throw Error("cannot stat " + t->path() + ": " + ec.message());
    sum.tables.push_back({fs::path(t->path()).stem().string(), t->rows(), sz});
    sum.parquet_bytes += sz;
  }
  return sum;
}

void print_summary(const Options& o, const Summary& m) {
  const auto& s = m.s;
  const auto& is = m.is;
  const auto& ps = m.ps;
  std::printf("input: %.3f GB, %" PRIu64 " Beast frames (%" PRIu64 " Mode A/C, %" PRIu64 " short, %" PRIu64
              " long, %" PRIu64 " status skipped), %.2f h of traffic\n",
              m.input_bytes / 1e9, is.frames, is.mode_ac, is.mode_s_short, is.mode_s_long, is.status_skipped,
              m.traffic_s() / 3600.0);
  std::printf("parser: %" PRIu64 " truncated, %" PRIu64 " bad type, %" PRIu64 " bytes skipped; counter: %" PRIu64
              " wraps, %" PRIu64 " resets, %" PRIu64 " out of order\n",
              ps.truncated, ps.bad_type, ps.skipped_bytes, is.clock_wraps, is.clock_resets, is.out_of_order);
  std::printf("decode: %" PRIu64 " messages written, %" PRIu64 " bad CRC, %" PRIu64 " bad length, %" PRIu64
              " unknown DF, %" PRIu64 " Address/Parity from unconfirmed aircraft dropped\n",
              s.written, s.bad_crc, s.bad_len, s.unknown_df, s.ap_unconfirmed);
  std::printf("positions: airborne %" PRIu64 " (%" PRIu64 " global, %" PRIu64 " local, %" PRIu64
              " unresolved, %" PRIu64 " rejected by speed check); surface %" PRIu64 " (%" PRIu64 " located)\n",
              s.air_pos, s.air_global, s.air_local, s.air_none, s.air_rejected, s.sfc_pos, s.sfc_located);
  if (m.clock_correction_ns != 0)
    std::printf("clock: moved by %+.3f s to the --start time\n", m.clock_correction_ns / 1e9);
  if (m.have_receiver)
    std::printf("receiver: %.4f, %.4f%s\n", m.receiver.lat, m.receiver.lon, m.receiver_estimated ? " (estimated)" : "");
  std::printf("msg_id range: %" PRIu64 "..%" PRIu64 " (next capture: --id-offset %" PRIu64 ")\n", o.id_offset + 1,
              o.id_offset + m.last_id, o.id_offset + m.last_id);
  std::printf("tables:");
  for (const auto& t : m.tables) std::printf(" %s=%" PRId64, t.name.c_str(), t.rows);
  std::printf("\nwrote %.1f MB of Parquet to %s in %.1f s (%.0f MB/s input)\n", m.parquet_bytes / 1e6,
              o.out_dir.c_str(), m.elapsed_s, m.input_bytes / 1e6 / std::max(m.elapsed_s, 1e-9));
}

// Minimal pretty-printing JSON writer: nested objects of numbers, strings,
// booleans and nulls, which is all the stats report needs.
class JsonWriter {
 public:
  JsonWriter& open(const char* k) {
    key(k);
    s_ += '{';
    ++depth_;
    first_ = true;
    return *this;
  }
  JsonWriter& close() {
    --depth_;
    if (!first_) {
      s_ += '\n';
      s_.append(2 * static_cast<std::size_t>(depth_), ' ');
    }
    s_ += '}';
    first_ = false;
    return *this;
  }
  JsonWriter& u(const char* k, std::uint64_t v) { key(k); s_ += std::to_string(v); return *this; }
  JsonWriter& i(const char* k, std::int64_t v) { key(k); s_ += std::to_string(v); return *this; }
  JsonWriter& f(const char* k, double v, int decimals) {
    key(k);
    if (!std::isfinite(v)) {
      s_ += "null";
    } else {
      char b[64];
      std::snprintf(b, sizeof b, "%.*f", decimals, v);
      s_ += b;
    }
    return *this;
  }
  JsonWriter& b(const char* k, bool v) { key(k); s_ += v ? "true" : "false"; return *this; }
  JsonWriter& str(const char* k, const std::string& v) { key(k); s_ += '"' + json_escape(v) + '"'; return *this; }
  JsonWriter& null(const char* k) { key(k); s_ += "null"; return *this; }
  // The finished document (all objects but the root closed).
  std::string text() const { return s_ + "\n}\n"; }

 private:
  void key(const char* k) {
    s_ += first_ ? "\n" : ",\n";
    s_.append(2 * static_cast<std::size_t>(depth_), ' ');
    s_ += '"';
    s_ += json_escape(k);
    s_ += "\": ";
    first_ = false;
  }
  std::string s_ = "{";
  int depth_ = 1;
  bool first_ = true;
};

// Stats JSON schema version: bump on incompatible changes (docs/converter.md).
constexpr int kStatsSchema = 1;

std::string stats_json(const Options& o, const Summary& m) {
  const auto& s = m.s;
  const auto& is = m.is;
  JsonWriter j;
  j.i("schema", kStatsSchema).str("beast2parquet_version", B2P_VERSION);
  j.open("run").str("started_utc", m.run_started_utc).f("elapsed_s", m.elapsed_s, 3).close();
  j.open("input").str("path", o.in).u("bytes", m.input_bytes).close();
  j.open("start");
  if (o.have_start) j.str("time_utc", iso_utc(o.start_ns)); else j.null("time_utc");
  j.i("ns", o.start_ns)
      .str("source", o.start_source == StartSource::kOption     ? "option"
                     : o.start_source == StartSource::kFileName ? "file_name"
                                                                : "none")
      .close();
  j.open("frames")
      .u("total", is.frames)
      .u("mode_ac", is.mode_ac)
      .u("mode_s_short", is.mode_s_short)
      .u("mode_s_long", is.mode_s_long)
      .u("status_skipped", is.status_skipped)
      .u("outside_window", is.outside_window)
      .f("traffic_hours", m.traffic_s() / 3600.0, 6)
      .close();
  j.open("parser").u("truncated", m.ps.truncated).u("bad_type", m.ps.bad_type).u("skipped_bytes", m.ps.skipped_bytes).close();
  j.open("counter").u("wraps", is.clock_wraps).u("resets", is.clock_resets).u("out_of_order", is.out_of_order).close();
  j.open("decode")
      .u("messages_written", s.written)
      .u("bad_crc", s.bad_crc)
      .u("bad_length", s.bad_len)
      .u("unknown_df", s.unknown_df)
      .u("ap_unconfirmed_dropped", s.ap_unconfirmed)
      .close();
  j.open("positions");
  j.open("airborne")
      .u("total", s.air_pos)
      .u("global", s.air_global)
      .u("local", s.air_local)
      .u("unresolved", s.air_none)
      .u("rejected", s.air_rejected)
      .close();
  j.open("surface").u("total", s.sfc_pos).u("located", s.sfc_located).close();
  j.close();
  if (m.have_receiver) {
    j.open("receiver").f("lat", m.receiver.lat, 6).f("lon", m.receiver.lon, 6).b("estimated", m.receiver_estimated).close();
  } else {
    j.null("receiver");
  }
  j.open("msg_id");
  if (m.last_id > 0) j.u("first", o.id_offset + 1).u("last", o.id_offset + m.last_id);
  else j.null("first").null("last");
  j.u("next_id_offset", o.id_offset + m.last_id).close();
  j.str("out_dir", o.out_dir);
  j.open("tables");
  for (const auto& t : m.tables) j.open(t.name.c_str()).i("rows", t.rows).u("bytes", t.bytes).close();
  j.close();
  j.u("parquet_bytes", m.parquet_bytes);
  return j.text();
}

// Write `text` to `path` through a temporary file in the same directory, so
// the file is either the old one or the complete new one.
void write_file_atomic(const std::string& path, const std::string& text) {
  const std::string tmp = path + ".tmp-" + std::to_string(::getpid());
  std::FILE* f = std::fopen(tmp.c_str(), "wb");
  if (!f) throw Error("cannot write " + tmp + ": " + std::strerror(errno));
  const bool ok = std::fwrite(text.data(), 1, text.size(), f) == text.size();
  const int err = errno;
  if (std::fclose(f) != 0 || !ok) {
    std::remove(tmp.c_str());
    throw Error("cannot write " + tmp + ": " + std::strerror(ok ? errno : err));
  }
  std::error_code ec;
  fs::rename(tmp, path, ec);
  if (ec) {
    std::remove(tmp.c_str());
    throw Error("cannot rename " + tmp + " to " + path + ": " + ec.message());
  }
}

}  // namespace

int main(int argc, char** argv) {
  const Options o = parse_args(argc, argv);
  install_signal_handlers();

  std::FILE* in = o.in == "-" ? stdin : std::fopen(o.in.c_str(), "rb");
  if (!in) {
    std::fprintf(stderr, "beast2parquet: %s: %s\n", o.in.c_str(), std::strerror(errno));
    return 1;
  }

  Summary sum;
  try {
    Staging out(o.out_dir, o.force);
    sum = convert(o, in, out.dir());
    check_interrupt();  // a signal during the final writes still discards them
    std::vector<std::string> files;
    for (const auto& t : sum.tables) files.push_back(t.name + ".parquet");
    out.commit(files);
  } catch (const Interrupted&) {
    std::fprintf(stderr, "beast2parquet: interrupted (%s); nothing written to %s\n", strsignal(g_signal),
                 o.out_dir.c_str());
    return 128 + g_signal;
  } catch (const std::exception& e) {
    std::fprintf(stderr, "beast2parquet: %s\nbeast2parquet: failed; nothing written to %s\n", e.what(),
                 o.out_dir.c_str());
    return 1;
  }
  if (in != stdin) std::fclose(in);

  // The tables are in place from here on; what can still fail is reporting.
  print_summary(o, sum);
  if (std::fflush(stdout) != 0) {
    std::fprintf(stderr, "beast2parquet: cannot write the summary to stdout: %s\n", std::strerror(errno));
    return 1;
  }
  if (!o.stats_json.empty()) {
    try {
      write_file_atomic(o.stats_json, stats_json(o, sum));
    } catch (const std::exception& e) {
      std::fprintf(stderr, "beast2parquet: --stats-json: %s (the tables in %s are complete)\n", e.what(),
                   o.out_dir.c_str());
      return 1;
    }
  }
  return 0;
}
