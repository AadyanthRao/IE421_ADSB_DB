#pragma once

// Pure helpers of beast2parquet (time parsing, geometry, field formatting),
// kept in a header so converter/tests/test_util.cpp can test them directly.

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <string>

#include "adsb/modes/cpr.hpp"

namespace b2p {

// Days since 1970-01-01 of a proleptic Gregorian date (H. Hinnant).
inline std::int64_t days_from_civil(std::int64_t y, unsigned m, unsigned d) {
  y -= m <= 2;
  const std::int64_t era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = static_cast<unsigned>(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<std::int64_t>(doe) - 719468;
}

inline std::int64_t civil_to_ns(int Y, int M, int D, int h, int m, int s) {
  const std::int64_t days = days_from_civil(Y, static_cast<unsigned>(M), static_cast<unsigned>(D));
  return ((days * 86400) + h * 3600 + m * 60 + s) * 1'000'000'000LL;
}

// "2026-11-19T09:36:00-06:00", "2026-11-19T15:36:00Z", "2026-11-19T15:36:00.123456Z".
inline bool parse_iso(const char* s, std::int64_t& out) {
  int Y, M, D, h, m, sec, used = 0;
  if (std::sscanf(s, "%4d-%2d-%2dT%2d:%2d:%2d%n", &Y, &M, &D, &h, &m, &sec, &used) < 6) return false;
  const char* p = s + used;
  std::int64_t frac_ns = 0;
  if (*p == '.') {
    ++p;
    std::int64_t scale = 100'000'000;
    while (*p >= '0' && *p <= '9') {
      frac_ns += (*p - '0') * scale;
      scale /= 10;
      ++p;
    }
  }
  char rest[16] = {};
  std::snprintf(rest, sizeof rest, "%s", p);
  std::int64_t off_s = 0;
  if (std::strcmp(rest, "Z") == 0) {
    off_s = 0;
  } else if ((rest[0] == '+' || rest[0] == '-') && std::strlen(rest) == 6 && rest[3] == ':') {
    const int oh = (rest[1] - '0') * 10 + (rest[2] - '0');
    const int om = (rest[4] - '0') * 10 + (rest[5] - '0');
    off_s = (oh * 3600 + om * 60) * (rest[0] == '-' ? -1 : 1);
  } else {
    return false;
  }
  out = civil_to_ns(Y, M, D, h, m, sec) + frac_ns - off_s * 1'000'000'000LL;
  return true;
}

// Leading YYYYMMDDhhmmss of a file name, as local time at `offset_h`.
inline bool parse_filename_time(const std::string& path, double offset_h, std::int64_t& out) {
  const std::string name = std::filesystem::path(path).filename().string();
  if (name.size() < 14) return false;
  for (int i = 0; i < 14; ++i) {
    if (name[static_cast<std::size_t>(i)] < '0' || name[static_cast<std::size_t>(i)] > '9') return false;
  }
  auto n = [&](int a, int len) { return std::stoi(name.substr(static_cast<std::size_t>(a), static_cast<std::size_t>(len))); };
  const int Y = n(0, 4), M = n(4, 2), D = n(6, 2), h = n(8, 2), m = n(10, 2), s = n(12, 2);
  if (M < 1 || M > 12 || D < 1 || D > 31 || h > 23 || m > 59 || s > 60) return false;
  out = civil_to_ns(Y, M, D, h, m, s) - static_cast<std::int64_t>(std::llround(offset_h * 3600.0)) * 1'000'000'000LL;
  return true;
}

inline std::string iso_utc(std::int64_t ns) {
  const std::int64_t secs = ns / 1'000'000'000LL;
  const std::time_t t = static_cast<std::time_t>(secs);
  std::tm tm{};
  gmtime_r(&t, &tm);
  char buf[32];
  std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &tm);
  return buf;
}

constexpr double kPi = 3.14159265358979323846;
constexpr double kEarthNm = 3440.065;  // mean Earth radius in nautical miles

// Great-circle (haversine) distance.
inline double distance_nm(const adsb::modes::LatLon& a, const adsb::modes::LatLon& b) {
  const double p1 = a.lat * kPi / 180, p2 = b.lat * kPi / 180;
  const double dp = p2 - p1, dl = (b.lon - a.lon) * kPi / 180;
  const double h = std::sin(dp / 2) * std::sin(dp / 2) + std::cos(p1) * std::cos(p2) * std::sin(dl / 2) * std::sin(dl / 2);
  return 2 * kEarthNm * std::asin(std::min(1.0, std::sqrt(h)));
}

inline std::string hex6(std::uint32_t icao) {
  char b[8];
  std::snprintf(b, sizeof b, "%06X", icao & 0xFFFFFFu);
  return b;
}

// Squawks are stored by the decoder as four octal digits in hex nibbles (7700 = 0x7700).
inline std::string squawk_str(std::uint16_t sq) {
  char b[8];
  std::snprintf(b, sizeof b, "%04X", sq);
  return b;
}

// Emitter category, (set << 4) | category with set 0xA..0xD, as "A3"; 0 = none.
inline std::string category_str(std::uint8_t c) {
  if (c == 0) return "";
  char b[4];
  std::snprintf(b, sizeof b, "%c%u", 'A' + ((c >> 4) - 0xA), c & 0xF);
  return b;
}

inline std::string trim_callsign(const char cs[8]) {
  std::string s(cs, 8);
  while (!s.empty() && (s.back() == ' ' || s.back() == '\0')) s.pop_back();
  return s;
}

}  // namespace b2p
