#include "dedup/dedup.hpp"

#include <gtest/gtest.h>
#include <rapidcheck/gtest.h>

#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace dedup {
namespace {

TEST(Dedup, V01_FirstRequestIsApplied) {
  std::vector<std::string> applied;
  DedupProcessor proc;
  EXPECT_EQ(proc.Process("r1", [&] { applied.emplace_back("r1"); }), Outcome::kApplied);
  EXPECT_EQ(applied, std::vector<std::string>{"r1"});
}

RC_GTEST_PROP(Dedup, V02_EachIdAppliedExactlyOnce, ()) {
  const auto raw = *rc::gen::container<std::vector<int>>(rc::gen::inRange(0, 6));
  std::map<std::string, int> counts;
  std::set<std::string> ids;
  DedupProcessor proc;
  for (const int i : raw) {
    const std::string id = std::to_string(i);
    ids.insert(id);
    proc.Process(id, [&] { ++counts[id]; });
  }
  RC_ASSERT(counts.size() == ids.size());
  for (const auto& [id, count] : counts) {
    RC_ASSERT(count == 1);
  }
}

// V-03: replays the DedupRace counterexample (a duplicate arrives in the apply window).
TEST(Dedup, V03_DuplicateDuringApplyWindowIsNotReapplied) {
  std::vector<std::string> applied;
  DedupProcessor* self = nullptr;
  DedupProcessor proc(
      [&](const std::string& id) { self->Process(id, [&] { applied.push_back(id); }); });
  self = &proc;
  proc.Process("r1", [&] { applied.emplace_back("r1"); });
  EXPECT_EQ(applied, std::vector<std::string>{"r1"});
}

// V-04: replays the AckedImpliesApplied counterexample (an in-flight duplicate is not acked).
TEST(Dedup, V04_InFlightDuplicateIsNotAcked) {
  std::vector<Outcome> outcomes;
  DedupProcessor* self = nullptr;
  DedupProcessor proc([&](const std::string& id) { outcomes.push_back(self->Process(id, [] {})); });
  self = &proc;
  proc.Process("r1", [] {});
  EXPECT_EQ(outcomes, std::vector<Outcome>{Outcome::kInProgress});
  EXPECT_FALSE(Acknowledge(Outcome::kInProgress));
  EXPECT_EQ(proc.Process("r1", [] {}), Outcome::kAlreadyDone);
  EXPECT_TRUE(Acknowledge(Outcome::kAlreadyDone));
}

TEST(Dedup, V05_FailedEffectReleasesTheClaim) {
  DedupProcessor proc;
  EXPECT_THROW(proc.Process("r1", [] { throw std::runtime_error("effect failed"); }),
               std::runtime_error);
  std::vector<std::string> applied;
  EXPECT_EQ(proc.Process("r1", [&] { applied.emplace_back("r1"); }), Outcome::kApplied);
  EXPECT_EQ(applied, std::vector<std::string>{"r1"});
}

}  // namespace
}  // namespace dedup
