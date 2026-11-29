# software-factory C++ baseline (CMake + CTest + GoogleTest + RapidCheck).
# Rename `yourproj`, list your sources per layer, keep the layer targets in step with layers.json.
cmake_minimum_required(VERSION 3.25)
project(yourproj LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Strict warnings on our own targets only; the `factory` preset turns warnings into errors.
set(PROJECT_WARNINGS -Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wshadow
    -Wnon-virtual-dtor -Wold-style-cast -Wcast-align -Woverloaded-virtual -Wnull-dereference)

# --- production code: one library per layer --------------------------------------------------
# Linking expresses the allowed dependency direction (domain <- app <- adapters). Together with
# tools/check_layers.py (the `layers` test), a forbidden include fails the gate.
add_library(yourproj_domain src/domain/TODO.cpp)
target_include_directories(yourproj_domain PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_compile_options(yourproj_domain PRIVATE ${PROJECT_WARNINGS})

add_library(yourproj_app src/app/TODO.cpp)
target_link_libraries(yourproj_app PUBLIC yourproj_domain)
target_compile_options(yourproj_app PRIVATE ${PROJECT_WARNINGS})

# --- tests ------------------------------------------------------------------------------------
include(CTest)
if(BUILD_TESTING)
  include(FetchContent)
  # Pinned and always fetched: find_package(GTest) can pick up an incompatible copy (e.g. from
  # conda on PATH). SYSTEM keeps third-party headers from tripping our -Werror warnings.
  set(INSTALL_GTEST OFF CACHE BOOL "" FORCE)
  FetchContent_Declare(googletest
    URL https://github.com/google/googletest/archive/refs/tags/v1.14.0.tar.gz
    URL_HASH SHA256=8ad598c73ad796e0d8280b082cebd82a630d73e73cd3c70057938a6501bba5d7
    SYSTEM)
  FetchContent_MakeAvailable(googletest)

  # RapidCheck: property-based tests (RC_GTEST_PROP), incl. stateful testing (rc::state).
  set(RC_ENABLE_GTEST ON CACHE BOOL "" FORCE)
  FetchContent_Declare(rapidcheck
    URL https://github.com/emil-e/rapidcheck/archive/2c3c4365aca21ef4e612768fdc95b1ce8b39a651.tar.gz
    URL_HASH SHA256=d7c87d2a728b9cd7adec09aed44f34938cd1b0928b373f9b490c5b2f6d5ab9dc
    SYSTEM)
  FetchContent_MakeAvailable(rapidcheck)
  set_target_properties(rapidcheck rapidcheck_gtest PROPERTIES COMPILE_WARNING_AS_ERROR OFF)

  add_executable(yourproj_tests tests/TODO_test.cpp)
  target_link_libraries(yourproj_tests PRIVATE yourproj_app GTest::gtest_main rapidcheck rapidcheck_gtest)
  target_compile_options(yourproj_tests PRIVATE ${PROJECT_WARNINGS})

  include(GoogleTest)
  # GTEST_SKIP must show up as "skipped" in ctest's JUnit report (the factory gate rejects skips).
  gtest_discover_tests(yourproj_tests PROPERTIES SKIP_REGULAR_EXPRESSION "\\[  SKIPPED \\]")

  # Architecture rule (the DC-OO `architecture` row): include directions from layers.json.
  find_package(Python3 REQUIRED COMPONENTS Interpreter)
  add_test(NAME layers
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tools/check_layers.py
            ${CMAKE_CURRENT_SOURCE_DIR}/layers.json)
endif()
