#include "dedup/dedup.hpp"

#include <utility>

namespace dedup {

DedupProcessor::DedupProcessor(ClaimedHook on_claimed) : on_claimed_(std::move(on_claimed)) {}

Outcome DedupProcessor::Process(const std::string& request_id,
                                const std::function<void()>& effect) {
  {
    const std::scoped_lock lock(mutex_);
    if (done_.contains(request_id)) {
      return Outcome::kAlreadyDone;
    }
    if (!claimed_.insert(request_id).second) {
      return Outcome::kInProgress;
    }
  }
  try {
    if (on_claimed_) {
      on_claimed_(request_id);
    }
    effect();
  } catch (...) {
    const std::scoped_lock lock(mutex_);
    claimed_.erase(request_id);
    throw;
  }
  const std::scoped_lock lock(mutex_);
  done_.insert(request_id);
  return Outcome::kApplied;
}

}  // namespace dedup
