// make_encounter: write a small scripted Beast capture with a known answer,
// for end-to-end tests of beast2parquet and risk/collision_risk.py.
//
//   make_encounter OUT.beast TRUTH.csv
//
// Eight aircraft fly straight lines near Willard Airport (CMI) for 600 s:
//   AAA001 / AAA002  converge: 0.50 NM apart with 300 ft between them at
//                    t = 240 s; true closest approach 0.34 NM about 2.4 s
//                    later (the riskiest pair)
//   AAA003 / AAA004  same altitude, parallel, 5 NM apart  (never close)
//   AAA005 / AAA006  2.0 NM apart with 2000 ft between them at t = 400 s
//                    (closest approach 1.41 NM)
//   AAA007           alone, climbing
//   AAA008           taxiing on the surface at CMI
// Each airborne aircraft sends airborne position (alternating even / odd) and
// velocity at 2 Hz, identification every 5 s, a DF11 every second and DF4 /
// DF5 replies every 3 s; the surface one sends surface positions at 1 Hz.
// TRUTH.csv has the true position of every aircraft once a second.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>

#include "adsb/ingest/beast.hpp"
#include "adsb/modes/cpr.hpp"
#include "adsb/modes/encoder.hpp"

using namespace adsb;

namespace {

constexpr double kPi = 3.14159265358979323846;
constexpr double kLat0 = 40.0392, kLon0 = -88.2781;  // CMI
constexpr double kNmPerDegLat = 60.0;

struct Ac {
  std::uint32_t icao;
  const char* callsign;
  double east0_nm, north0_nm;  // position at t = 0 relative to CMI
  double alt0_ft;
  double gs_kt, track_deg, vr_fpm;
  bool surface;
};

void pos_at(const Ac& a, double t, double& lat, double& lon, double& alt) {
  const double e = a.east0_nm + a.gs_kt * t / 3600.0 * std::sin(a.track_deg * kPi / 180);
  const double n = a.north0_nm + a.gs_kt * t / 3600.0 * std::cos(a.track_deg * kPi / 180);
  lat = kLat0 + n / kNmPerDegLat;
  lon = kLon0 + e / (kNmPerDegLat * std::cos(kLat0 * kPi / 180));
  alt = a.alt0_ft + a.vr_fpm * t / 60.0;
}

// An aircraft on `track` through (e,n) at time tc: its position at t = 0.
Ac through(std::uint32_t icao, const char* cs, double e, double n, double tc, double alt, double gs, double track,
           double vr = 0) {
  Ac a{icao, cs, 0, 0, alt - vr * tc / 60.0, gs, track, vr, false};
  a.east0_nm = e - gs * tc / 3600.0 * std::sin(track * kPi / 180);
  a.north0_nm = n - gs * tc / 3600.0 * std::cos(track * kPi / 180);
  return a;
}

// Collects frames, then writes them in time order (a receiver's output is in
// time order; the script above produces them aircraft by aircraft).
struct Writer {
  std::FILE* f;
  std::uint64_t tick0 = 0x00FF'FFFF'0000ULL;  // arbitrary start of the 12 MHz counter
  std::uint64_t frames = 0;
  std::vector<std::pair<double, ingest::BeastFrame>> pending;
  void put(double t, const modes::Frame& fr, std::uint8_t signal) {
    ingest::BeastFrame b;
    b.type = fr.len == 7 ? ingest::BeastType::kModeSShort : ingest::BeastType::kModeSLong;
    b.len = fr.len;
    b.signal = signal;
    b.timestamp = (tick0 + static_cast<std::uint64_t>(std::llround(t * 12e6))) & ((1ULL << 48) - 1);
    std::memcpy(b.payload, fr.bytes, fr.len);
    pending.emplace_back(t, b);
  }
  void flush() {
    std::stable_sort(pending.begin(), pending.end(),
                     [](const auto& x, const auto& y) { return x.first < y.first; });
    for (const auto& [t, b] : pending) {
      std::uint8_t out[ingest::kBeastMaxEncodedLen];
      const std::size_t n = ingest::beast_encode(b, out);
      std::fwrite(out, 1, n, f);
      ++frames;
    }
    pending.clear();
  }
};

}  // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    std::fprintf(stderr, "usage: make_encounter OUT.beast TRUTH.csv\n");
    return 1;
  }
  std::vector<Ac> fleet;
  // Riskiest pair: both reach the same point; one is offset 0.5 NM sideways.
  fleet.push_back(through(0xAAA001, "AAA001  ", 0.0, 0.0, 240, 11000, 420, 90));
  fleet.push_back(through(0xAAA002, "AAA002  ", 0.5, 0.0, 240, 11300, 380, 0));
  // Parallel, 5 NM apart, same level.
  fleet.push_back(through(0xAAA003, "AAA003  ", -10.0, 15.0, 300, 24000, 450, 270));
  fleet.push_back(through(0xAAA004, "AAA004  ", -10.0, 20.0, 300, 24000, 450, 270));
  // Cross 2 NM apart, 2000 ft between them.
  fleet.push_back(through(0xAAA005, "AAA005  ", 15.0, -12.0, 400, 30000, 470, 45));
  fleet.push_back(through(0xAAA006, "AAA006  ", 15.0 + 2.0 / std::sqrt(2.0), -12.0 - 2.0 / std::sqrt(2.0), 400,
                          32000, 470, 315));
  // Alone, climbing.
  fleet.push_back(Ac{0xAAA007, "AAA007  ", 30.0, 30.0, 5000, 300, 200, 1500, false});
  // Taxiing at CMI.
  fleet.push_back(Ac{0xAAA008, "AAA008  ", 0.2, -0.3, 0, 15, 180, 0, true});

  Writer w{std::fopen(argv[1], "wb")};
  std::FILE* truth = std::fopen(argv[2], "w");
  if (!w.f || !truth) {
    std::perror("open");
    return 1;
  }
  std::fprintf(truth, "icao,t_s,lat,lon,alt_ft,gs_kt,track_deg,vrate_fpm,on_ground\n");

  constexpr double kDuration = 600.0;
  for (int step = 0; step < static_cast<int>(kDuration * 2); ++step) {  // 0.5 s steps
    const double t0 = step * 0.5;
    for (std::size_t k = 0; k < fleet.size(); ++k) {
      const Ac& a = fleet[k];
      const double t = t0 + 0.01 * static_cast<double>(k);  // stagger aircraft within a step
      double lat, lon, alt;
      pos_at(a, t, lat, lon, alt);
      const bool odd = (step & 1) != 0;
      const std::uint8_t sig = static_cast<std::uint8_t>(60 + 20 * k);
      if (step % 2 == 0) std::fprintf(truth, "%06X,%.2f,%.7f,%.7f,%.0f,%.1f,%.1f,%.0f,%d\n", a.icao, t, lat, lon, alt,
                                      a.gs_kt, a.track_deg, a.vr_fpm, a.surface ? 1 : 0);
      if (a.surface) {
        if (step % 2 == 0) {
          const auto cpr = modes::cpr_encode(lat, lon, (step / 2) & 1, true);
          w.put(t, modes::encode_surface_position(a.icao, a.gs_kt, a.track_deg, cpr), sig);
        }
        continue;
      }
      const auto cpr = modes::cpr_encode(lat, lon, odd, false);
      w.put(t, modes::encode_airborne_position(a.icao, static_cast<std::int32_t>(std::lround(alt / 25.0) * 25), cpr),
            sig);
      const double e_kt = a.gs_kt * std::sin(a.track_deg * kPi / 180);
      const double n_kt = a.gs_kt * std::cos(a.track_deg * kPi / 180);
      w.put(t + 0.2, modes::encode_velocity(a.icao, e_kt, n_kt, static_cast<std::int32_t>(a.vr_fpm)), sig);
      if (step % 10 == 0) w.put(t + 0.3, modes::encode_identification(a.icao, a.callsign, 0xA3), sig);
      if (step % 2 == 0) w.put(t + 0.4, modes::encode_df11(a.icao), sig);
      if (step % 6 == 0) {
        w.put(t + 0.45, modes::encode_df4(a.icao, static_cast<std::int32_t>(std::lround(alt / 100.0) * 100)), sig);
        w.put(t + 0.46, modes::encode_df5(a.icao, 0x1200 + static_cast<std::uint16_t>(k)), sig);
      }
    }
  }
  // An Address/Parity reply from an aircraft never seen otherwise: must be dropped.
  w.put(kDuration, modes::encode_df4(0xBADBAD, 10000), 50);
  w.flush();
  std::fclose(w.f);
  std::fclose(truth);
  std::fprintf(stderr, "wrote %llu frames\n", static_cast<unsigned long long>(w.frames));
  return 0;
}
