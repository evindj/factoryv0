cmake_minimum_required(VERSION 3.25)
project(dedup_sample LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Strict warnings on our own targets only (third-party code is not ours to fix).
set(PROJECT_WARNINGS -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wshadow
    -Wnon-virtual-dtor -Wold-style-cast -Wcast-align -Woverloaded-virtual -Wnull-dereference)

# --- production code: one library target per layer (see layers.json) -------------------------
add_library(dedup src/dedup.cpp)
target_include_directories(dedup PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_compile_options(dedup PRIVATE ${PROJECT_WARNINGS})

# --- tests ------------------------------------------------------------------------------------
include(CTest)
if(BUILD_TESTING)
  include(FetchContent)
  # Pinned GoogleTest, always fetched: find_package(GTest) can pick up an incompatible copy
  # (e.g. from conda on PATH) and link against the wrong libstdc++.
  set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
  FetchContent_Declare(googletest
    URL https://github.com/google/googletest/archive/refs/tags/v1.14.0.tar.gz
    URL_HASH SHA256=8ad598c73ad796e0d8280b082cebd82a630d73e73cd3c70057938a6501bba5d7
    SYSTEM)
  FetchContent_MakeAvailable(googletest)

  # RapidCheck: property-based testing (has no releases, so a commit is pinned).
  set(RC_ENABLE_GTEST ON CACHE BOOL "" FORCE)
  FetchContent_Declare(rapidcheck
    URL https://github.com/emil-e/rapidcheck/archive/2c3c4365aca21ef4e612768fdc95b1ce8b39a651.tar.gz
    URL_HASH SHA256=d7c87d2a728b9cd7adec09aed44f34938cd1b0928b373f9b490c5b2f6d5ab9dc
    SYSTEM)  # SYSTEM: its headers do not trip our -Werror warnings
  FetchContent_MakeAvailable(rapidcheck)
  set_target_properties(rapidcheck rapidcheck_gtest PROPERTIES COMPILE_WARNING_AS_ERROR OFF)

  add_executable(dedup_tests tests/dedup_test.cpp tests/dedup_concurrency_test.cpp)
  target_link_libraries(dedup_tests PRIVATE dedup GTest::gtest_main rapidcheck rapidcheck_gtest)
  target_compile_options(dedup_tests PRIVATE ${PROJECT_WARNINGS})

  include(GoogleTest)
  # GTEST_SKIP must show up as "skipped" in ctest's JUnit report (the factory gate rejects skips).
  gtest_discover_tests(dedup_tests PROPERTIES SKIP_REGULAR_EXPRESSION "\\[  SKIPPED \\]")

  # Architecture rule (DC-OO): layer include directions from layers.json.
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  add_test(NAME layers
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tools/check_layers.py
            ${CMAKE_CURRENT_SOURCE_DIR}/layers.json)
endif()
