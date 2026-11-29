// Many threads race on the same ids. Meaningful under the `tsan` preset, where ThreadSanitizer
// also reports data races that the assertions cannot see.
#include <gtest/gtest.h>

#include <array>
#include <atomic>
#include <cstddef>
#include <string>
#include <thread>
#include <vector>

#include "dedup/dedup.hpp"

namespace dedup {
namespace {

TEST(Dedup, V06_ConcurrentDuplicatesApplyEachIdOnce) {
  constexpr std::size_t kIds = 64;
  constexpr int kThreads = 8;
  std::array<std::atomic<int>, kIds> applied{};
  DedupProcessor proc;
  std::vector<std::thread> threads;
  threads.reserve(kThreads);
  for (int t = 0; t < kThreads; ++t) {
    threads.emplace_back([&] {
      for (std::size_t i = 0; i < kIds; ++i) {
        // A not-acked (in-progress) duplicate is retried by the client until acked.
        while (!Acknowledge(proc.Process(std::to_string(i), [&] { ++applied.at(i); }))) {
          std::this_thread::yield();
        }
      }
    });
  }
  for (auto& thread : threads) {
    thread.join();
  }
  for (std::size_t i = 0; i < kIds; ++i) {
    EXPECT_EQ(applied.at(i).load(), 1) << "id " << i;
  }
}

}  // namespace
}  // namespace dedup
