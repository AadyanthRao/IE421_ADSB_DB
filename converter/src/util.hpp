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

// Whether Y-M-D h:m:s is a real calendar date and time of day (s = 60 allowed
// for a leap second).
inline bool valid_civil(int Y, int M, int D, int h, int m, int s) {
  static constexpr int kDays[12] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
  if (M < 1 || M > 12 || D < 1 || h < 0 || h > 23 || m < 0 || m > 59 || s < 0 || s > 60) return false;
  const bool leap = (Y % 4 == 0 && Y % 100 != 0) || Y % 400 == 0;
  return D <= kDays[M - 1] + (M == 2 && leap ? 1 : 0);
}

// Value of the `n` decimal digits at `p`, or -1 if any of them is not a digit.
inline int fixed_digits(const char* p, int n) {
  int v = 0;
  for (int i = 0; i < n; ++i) {
    if (p[i] < '0' || p[i] > '9') return -1;
    v = v * 10 + (p[i] - '0');
  }
  return v;
}

// ISO 8601 date-time with a mandatory zone: "2026-11-19T09:36:00-06:00",
// "2026-11-19T15:36:00Z", "2026-11-19T15:36:00.123456Z" (fraction to the ns,
// further digits ignored). Fields have their fixed widths; anything else,
// including an impossible date or time, is rejected.
inline bool parse_iso(const char* s, std::int64_t& out) {
  if (std::strlen(s) < 20 || s[4] != '-' || s[7] != '-' || s[10] != 'T' || s[13] != ':' || s[16] != ':') return false;
  const int Y = fixed_digits(s, 4), M = fixed_digits(s + 5, 2), D = fixed_digits(s + 8, 2);
  const int h = fixed_digits(s + 11, 2), m = fixed_digits(s + 14, 2), sec = fixed_digits(s + 17, 2);
  if (Y < 0 || !valid_civil(Y, M, D, h, m, sec)) return false;
  const char* p = s + 19;
  std::int64_t frac_ns = 0;
  if (*p == '.') {
    ++p;
    if (*p < '0' || *p > '9') return false;
    std::int64_t scale = 100'000'000;
    while (*p >= '0' && *p <= '9') {
      frac_ns += (*p - '0') * scale;
      scale /= 10;
      ++p;
    }
  }
  std::int64_t off_s = 0;
  if (std::strcmp(p, "Z") == 0) {
    off_s = 0;
  } else if ((p[0] == '+' || p[0] == '-') && std::strlen(p) == 6 && p[3] == ':') {
    const int oh = fixed_digits(p + 1, 2), om = fixed_digits(p + 4, 2);
    if (oh < 0 || oh > 23 || om < 0 || om > 59) return false;
    off_s = (oh * 3600 + om * 60) * (p[0] == '-' ? -1 : 1);
  } else {
    return false;
  }
  out = civil_to_ns(Y, M, D, h, m, sec) + frac_ns - off_s * 1'000'000'000LL;
  return true;
}

// Leading YYYYMMDDhhmmss of a file name, as local time at `offset_h`.
// Two naming styles are recognised, both local time at offset_h:
//   20261119093600_beast_binary.dat             YYYYMMDDhhmmss
//   20261214T192114.916818175_3rx_...           YYYYMMDDThhmmss[.fraction] (any number of digits, up to ns kept)
inline bool parse_filename_time(const std::string& path, double offset_h, std::int64_t& out) {
  const std::string name = std::filesystem::path(path).filename().string();
  const bool with_t = name.size() >= 15 && name[8] == 'T';
  if (name.size() < (with_t ? 15u : 14u)) return false;
  const char* c = name.c_str();
  const char* t = c + (with_t ? 9 : 8);  // start of hhmmss
  const int Y = fixed_digits(c, 4), M = fixed_digits(c + 4, 2), D = fixed_digits(c + 6, 2);
  const int h = fixed_digits(t, 2), m = fixed_digits(t + 2, 2), s = fixed_digits(t + 4, 2);
  if (Y < 0 || !valid_civil(Y, M, D, h, m, s)) return false;
  std::int64_t frac_ns = 0;
  const char* p = t + 6;
  if (with_t && *p == '.' && p[1] >= '0' && p[1] <= '9') {
    std::int64_t scale = 100'000'000;
    for (++p; *p >= '0' && *p <= '9'; ++p) {
      frac_ns += (*p - '0') * scale;
      scale /= 10;
    }
  } else if (!with_t && *p >= '0' && *p <= '9') {
    return false;  // more than 14 digits: not this format
  }
  out = civil_to_ns(Y, M, D, h, m, s) + frac_ns -
        static_cast<std::int64_t>(std::llround(offset_h * 3600.0)) * 1'000'000'000LL;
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

// `s` as the body of a JSON string: quotes, backslashes and control characters
// escaped; other bytes (UTF-8) passed through.
inline std::string json_escape(const std::string& s) {
  std::string o;
  o.reserve(s.size());
  for (const char ch : s) {
    const auto c = static_cast<unsigned char>(ch);
    switch (c) {
      case '"': o += "\\\""; break;
      case '\\': o += "\\\\"; break;
      case '\n': o += "\\n"; break;
      case '\r': o += "\\r"; break;
      case '\t': o += "\\t"; break;
      default:
        if (c < 0x20) {
          char b[8];
          std::snprintf(b, sizeof b, "\\u%04x", c);
          o += b;
        } else {
          o += ch;
        }
    }
  }
  return o;
}

}  // namespace b2p
