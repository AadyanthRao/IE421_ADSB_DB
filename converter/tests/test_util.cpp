// Unit tests of the pure helpers in src/util.hpp. Run with `ctest` from the
// build directory, or directly: converter/build/test_util

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <string>

#include "util.hpp"

namespace {

int g_failures = 0;
int g_checks = 0;

#define CHECK(cond)                                                    \
  do {                                                                 \
    ++g_checks;                                                        \
    if (!(cond)) {                                                     \
      ++g_failures;                                                    \
      std::fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #cond); \
    }                                                                  \
  } while (0)

#define CHECK_NEAR(a, b, tol) CHECK(std::fabs((a) - (b)) <= (tol))

constexpr std::int64_t kSec = 1'000'000'000LL;

// 2026-11-19T15:36:00Z in ns since the epoch (python: datetime(...).timestamp()).
constexpr std::int64_t kRef = 1795102560LL * kSec;

std::int64_t iso(const char* s) {
  std::int64_t v = -1;
  CHECK(b2p::parse_iso(s, v));
  return v;
}

bool iso_ok(const char* s) {
  std::int64_t v = 0;
  return b2p::parse_iso(s, v);
}

void test_days_from_civil() {
  using b2p::days_from_civil;
  CHECK(days_from_civil(1970, 1, 1) == 0);
  CHECK(days_from_civil(1969, 12, 31) == -1);
  CHECK(days_from_civil(2000, 3, 1) == 11017);
  CHECK(days_from_civil(2024, 2, 29) == 19782);
  CHECK(days_from_civil(2026, 11, 19) == 20776);
  CHECK(days_from_civil(2100, 3, 1) == 47541);
  CHECK(days_from_civil(1600, 3, 1) == -135080);
}

void test_parse_iso() {
  CHECK(iso("2026-11-19T15:36:00Z") == kRef);
  CHECK(iso("2026-11-19T09:36:00-06:00") == kRef);
  CHECK(iso("2026-11-19T21:06:00+05:30") == kRef);
  CHECK(iso("2026-11-19T15:36:00+00:00") == kRef);
  CHECK(iso("2026-11-19T15:36:00.25Z") == kRef + 250'000'000);
  CHECK(iso("2026-11-19T15:36:00.123456789Z") == kRef + 123'456'789);
  CHECK(iso("2026-11-19T15:36:00.1234567891Z") == kRef + 123'456'789);  // beyond ns: ignored
  CHECK(iso("2026-11-19T09:36:00.5-06:00") == kRef + 500'000'000);
  CHECK(iso("2024-02-29T00:00:00Z") == 19782 * 86400 * kSec);
  CHECK(iso("1970-01-01T00:00:00Z") == 0);

  CHECK(!iso_ok(""));
  CHECK(!iso_ok("garbage"));
  CHECK(!iso_ok("2026-11-19T15:36:00"));        // no zone
  CHECK(!iso_ok("2026-11-19 15:36:00Z"));       // space instead of T
  CHECK(!iso_ok("2026-11-19T15:36:00z"));
  CHECK(!iso_ok("2026-11-19T15:36:00+0600"));   // no colon in the offset
  CHECK(!iso_ok("2026-11-19T15:36:00+06"));
  CHECK(!iso_ok("2026-11-19T15:36:00+ab:cd"));  // non-digit offset
  CHECK(!iso_ok("2026-11-19T15:36:00+24:00"));
  CHECK(!iso_ok("2026-11-19T15:36:00Zjunk"));
  CHECK(!iso_ok("2026-11-19T15:36:00.Z"));      // dot without digits
  CHECK(!iso_ok("2026-1-19T15:36:00Z"));        // fields have fixed widths
  CHECK(!iso_ok("2026-13-01T00:00:00Z"));
  CHECK(!iso_ok("2026-00-01T00:00:00Z"));
  CHECK(!iso_ok("2026-02-29T00:00:00Z"));       // not a leap year
  CHECK(!iso_ok("2026-04-31T00:00:00Z"));
  CHECK(!iso_ok("2026-11-19T24:00:00Z"));
  CHECK(!iso_ok("2026-11-19T15:60:00Z"));
  CHECK(!iso_ok("2026-11-19T15:36:61Z"));
}

void test_parse_filename_time() {
  std::int64_t v = 0;
  CHECK(b2p::parse_filename_time("/data/20261119093600_beast_binary.dat", -6.0, v) && v == kRef);
  CHECK(b2p::parse_filename_time("20261119153600.dat", 0.0, v) && v == kRef);
  CHECK(b2p::parse_filename_time("20261119210600.dat", 5.5, v) && v == kRef);
  CHECK(!b2p::parse_filename_time("capture.dat", -6.0, v));
  CHECK(!b2p::parse_filename_time("2026111909360.dat", -6.0, v));      // 13 digits
  CHECK(!b2p::parse_filename_time("20261319093600.dat", -6.0, v));     // month 13
  CHECK(!b2p::parse_filename_time("20260230093600.dat", -6.0, v));     // Feb 30
  CHECK(!b2p::parse_filename_time("20261119253600.dat", -6.0, v));     // hour 25
  CHECK(!b2p::parse_filename_time("/20261119093600/x.dat", -6.0, v));  // only the file name counts
  // the newer recordings: 20261214T192114.916818175_3rx_..., Central time
  const std::int64_t kDec14 = b2p::civil_to_ns(2026, 12, 15, 1, 21, 14);  // 19:21:14 CST = 01:21:14 UTC next day
  CHECK(b2p::parse_filename_time("20261214T192114.916818175_3rx_4kvideo.zip", -6.0, v) && v == kDec14 + 916818175);
  CHECK(b2p::parse_filename_time("20261214T192114_rx1.dat", -6.0, v) && v == kDec14);
  CHECK(b2p::parse_filename_time("20261214T192114.5", -6.0, v) && v == kDec14 + 500'000'000);
  CHECK(b2p::parse_filename_time("20261214T192114.9168181751234_x", -6.0, v) && v == kDec14 + 916818175);  // beyond ns dropped
  CHECK(!b2p::parse_filename_time("20261214T19211.dat", -6.0, v));     // 5 time digits
  CHECK(!b2p::parse_filename_time("20261214T256000.dat", -6.0, v));    // hour 25
  CHECK(!b2p::parse_filename_time("202611190936001.dat", -6.0, v));    // 15 digits
}

void test_iso_utc() {
  CHECK(b2p::iso_utc(kRef) == "2026-11-19T15:36:00Z");
  CHECK(b2p::iso_utc(kRef + 999'999'999) == "2026-11-19T15:36:00Z");
  CHECK(b2p::iso_utc(0) == "1970-01-01T00:00:00Z");
}

void test_formatting() {
  CHECK(b2p::hex6(0xA1B2C3) == "A1B2C3");
  CHECK(b2p::hex6(0x00ABCD) == "00ABCD");
  CHECK(b2p::hex6(0xFFA1B2C3u) == "A1B2C3");  // only 24 bits
  CHECK(b2p::squawk_str(0x7700) == "7700");
  CHECK(b2p::squawk_str(0x0000) == "0000");
  CHECK(b2p::squawk_str(0x1200) == "1200");
  CHECK(b2p::category_str(0) == "");
  CHECK(b2p::category_str(0xA0) == "A0");
  CHECK(b2p::category_str(0xA3) == "A3");
  CHECK(b2p::category_str(0xB2) == "B2");
  CHECK(b2p::category_str(0xD7) == "D7");
  const char cs1[8] = {'A', 'A', 'L', '1', '2', '3', ' ', ' '};
  const char cs2[8] = {'U', 'A', 'L', '9', '\0', '\0', '\0', '\0'};
  const char cs3[8] = {' ', ' ', ' ', ' ', ' ', ' ', ' ', ' '};
  const char cs4[8] = {'N', '1', '2', '3', 'A', 'B', 'C', 'D'};
  CHECK(b2p::trim_callsign(cs1) == "AAL123");
  CHECK(b2p::trim_callsign(cs2) == "UAL9");
  CHECK(b2p::trim_callsign(cs3).empty());
  CHECK(b2p::trim_callsign(cs4) == "N123ABCD");
}

void test_distance_nm() {
  using b2p::distance_nm;
  const double one_deg = b2p::kEarthNm * b2p::kPi / 180;  // 60.04 NM
  CHECK_NEAR(distance_nm({40.0, -88.0}, {40.0, -88.0}), 0.0, 1e-12);
  CHECK_NEAR(distance_nm({0.0, 0.0}, {1.0, 0.0}), one_deg, 1e-9);
  CHECK_NEAR(distance_nm({0.0, 0.0}, {0.0, 1.0}), one_deg, 1e-9);
  CHECK_NEAR(distance_nm({60.0, 10.0}, {60.0, 11.0}), one_deg * 0.5, 1e-3);  // cos 60 = 0.5, to 3e-4 NM
  CHECK_NEAR(distance_nm({0.0, 179.5}, {0.0, -179.5}), one_deg, 1e-9);     // across the antimeridian
  CHECK_NEAR(distance_nm({0.0, 0.0}, {0.0, 180.0}), b2p::kEarthNm * b2p::kPi, 1e-9);  // antipodal
  CHECK_NEAR(distance_nm({90.0, 0.0}, {-90.0, 0.0}), b2p::kEarthNm * b2p::kPi, 1e-9);
  // ORD (41.9786, -87.9048) to CMI (40.0392, -88.2781): 117.66 NM
  CHECK_NEAR(distance_nm({41.9786, -87.9048}, {40.0392, -88.2781}), 117.66, 0.01);
}

void test_json_escape() {
  using b2p::json_escape;
  CHECK(json_escape("plain/path_1.dat") == "plain/path_1.dat");
  CHECK(json_escape("a\"b") == "a\\\"b");
  CHECK(json_escape("C:\\x") == "C:\\\\x");
  CHECK(json_escape("a\nb\tc") == "a\\nb\\tc");
  CHECK(json_escape(std::string("\x01", 1)) == "\\u0001");
  CHECK(json_escape("caf\xc3\xa9") == "caf\xc3\xa9");  // UTF-8 passes through
}

}  // namespace

int main() {
  test_days_from_civil();
  test_parse_iso();
  test_parse_filename_time();
  test_iso_utc();
  test_formatting();
  test_distance_nm();
  test_json_escape();
  std::printf("%d checks, %d failed\n", g_checks, g_failures);
  return g_failures == 0 ? 0 : 1;
}
