// Request de-duplication: each request id's side effect is applied at most once.
//
// Implements the design verified in fixtures/formal-sample/Dedup.tla (Atomic = TRUE): ids are
// atomically *claimed*, then marked *done* after the effect is applied. A duplicate of an
// in-flight id is not acknowledged (the client retries later), which is what keeps
// AckedImpliesApplied true.
#pragma once

#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <unordered_set>

namespace dedup {

enum class Outcome : std::uint8_t { kApplied, kAlreadyDone, kInProgress };

// Whether the caller may acknowledge the request to the client.
[[nodiscard]] constexpr bool Acknowledge(Outcome outcome) noexcept {
  return outcome != Outcome::kInProgress;
}

class DedupProcessor {
 public:
  // Test seam: runs between claiming an id and applying its effect, which is the window in
  // which the TLC counterexamples interleave a duplicate.
  using ClaimedHook = std::function<void(const std::string&)>;

  DedupProcessor() = default;
  explicit DedupProcessor(ClaimedHook on_claimed);

  // Applies `effect` unless `request_id` is already done or in flight. If `effect` throws,
  // the claim is released (so a retry can apply) and the exception propagates.
  Outcome Process(const std::string& request_id, const std::function<void()>& effect);

 private:
  std::mutex mutex_;
  std::unordered_set<std::string> claimed_;
  std::unordered_set<std::string> done_;
  ClaimedHook on_claimed_;
};

}  // namespace dedup
