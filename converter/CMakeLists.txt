cmake_minimum_required(VERSION 3.20)
# PROJECT_VERSION is the one place the beast2parquet version is defined
# (printed by --version and written to --stats-json).
project(ie421_adsb_db VERSION 1.1.0 LANGUAGES CXX)

# beast2parquet builds a handful of IE 421 Group 19's decoder sources directly
# (github.com/ryan-air/IE421-G19-ADSB, core/), so their whole pipeline (io_uring,
# AF_XDP, librtlsdr...) is not needed. Their repo is a git submodule at
# external/IE421-G19-ADSB (git clone --recursive, or git submodule update --init);
# a clone next to this project also works, or pass -DG19_CORE=<path>/core.
set(_g19_submodule "${CMAKE_CURRENT_SOURCE_DIR}/../external/IE421-G19-ADSB/core")
set(_g19_sibling "${CMAKE_CURRENT_SOURCE_DIR}/../../IE421-G19-ADSB/core")
if(EXISTS "${_g19_submodule}/include/adsb/modes/decoder.hpp")
  set(_g19_default "${_g19_submodule}")
else()
  set(_g19_default "${_g19_sibling}")
endif()
set(G19_CORE "${_g19_default}" CACHE PATH "Path to IE421-G19-ADSB/core")
if(NOT EXISTS "${G19_CORE}/include/adsb/modes/decoder.hpp")
  message(FATAL_ERROR "G19_CORE=${G19_CORE} does not contain include/adsb/modes/decoder.hpp.\n"
                      "Run: git submodule update --init   (or pass -DG19_CORE=<IE421-G19-ADSB clone>/core)")
endif()
message(STATUS "Group 19 decoder: ${G19_CORE}")

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()

# AddressSanitizer + UndefinedBehaviorSanitizer for robustness runs. Use a
# separate build directory:
#   cmake -S converter -B converter/build-asan -DADSB_SANITIZE=ON -DCMAKE_BUILD_TYPE=RelWithDebInfo
option(ADSB_SANITIZE "Build with -fsanitize=address,undefined (+ float-cast-overflow, which GCC leaves out of undefined)" OFF)
if(ADSB_SANITIZE)
  add_compile_options(-fsanitize=address,undefined,float-cast-overflow -fno-omit-frame-pointer -fno-sanitize-recover=undefined)
  add_link_options(-fsanitize=address,undefined,float-cast-overflow)
endif()

# Arrow + Parquet C++. Either an installed Arrow (find_package), or the C++
# libraries that ship inside the `pyarrow` wheel (pip install pyarrow), which
# is the easy route on WSL / Linux without a system Arrow package.
find_package(Arrow CONFIG QUIET)
find_package(Parquet CONFIG QUIET)
if(Arrow_FOUND AND Parquet_FOUND)
  message(STATUS "Using installed Arrow ${Arrow_VERSION}")
  set(ARROW_LIBS Parquet::parquet_shared Arrow::arrow_shared)
else()
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  execute_process(
    COMMAND "${Python3_EXECUTABLE}" -c
      "import pyarrow as pa; pa.create_library_symlinks(); print(pa.get_include()); print(pa.get_library_dirs()[0])"
    OUTPUT_VARIABLE PA_OUT RESULT_VARIABLE PA_RES OUTPUT_STRIP_TRAILING_WHITESPACE)
  if(NOT PA_RES EQUAL 0)
    message(FATAL_ERROR "Arrow C++ not found and `import pyarrow` failed. Run: pip install pyarrow")
  endif()
  string(REPLACE "\n" ";" PA_LIST "${PA_OUT}")
  list(GET PA_LIST 0 PYARROW_INCLUDE)
  list(GET PA_LIST 1 PYARROW_LIBDIR)
  message(STATUS "Using Arrow C++ from pyarrow: ${PYARROW_LIBDIR}")
  add_library(arrow_pa INTERFACE)
  target_include_directories(arrow_pa SYSTEM INTERFACE "${PYARROW_INCLUDE}")
  target_link_directories(arrow_pa INTERFACE "${PYARROW_LIBDIR}")
  target_link_libraries(arrow_pa INTERFACE parquet arrow)
  set(ARROW_LIBS arrow_pa)
  set(CMAKE_BUILD_RPATH "${PYARROW_LIBDIR}")
  set(CMAKE_INSTALL_RPATH "${PYARROW_LIBDIR}")
endif()

add_library(g19_modes STATIC
  ${G19_CORE}/src/modes/crc24.cpp
  ${G19_CORE}/src/modes/altitude.cpp
  ${G19_CORE}/src/modes/cpr.cpp
  ${G19_CORE}/src/modes/decoder.cpp)
target_include_directories(g19_modes PUBLIC ${G19_CORE}/include)

add_executable(beast2parquet src/beast2parquet.cpp)
target_link_libraries(beast2parquet PRIVATE g19_modes ${ARROW_LIBS})
target_compile_definitions(beast2parquet PRIVATE B2P_VERSION="${PROJECT_VERSION}")

add_executable(make_encounter tests/make_encounter.cpp ${G19_CORE}/src/modes/encoder.cpp)
target_link_libraries(make_encounter PRIVATE g19_modes)

# Unit tests of the pure helpers (src/util.hpp): ctest --test-dir converter/build
enable_testing()
add_executable(test_util tests/test_util.cpp)
target_include_directories(test_util PRIVATE src)
target_link_libraries(test_util PRIVATE g19_modes)
add_test(NAME util COMMAND test_util)

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
  target_compile_options(beast2parquet PRIVATE -Wall -Wextra)
  target_compile_options(test_util PRIVATE -Wall -Wextra)
endif()
