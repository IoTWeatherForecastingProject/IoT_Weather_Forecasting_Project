#pragma once

#include <stdint.h>

namespace station {

class RainAlertTest {
public:
    void start(bool wet, uint32_t now) {
        wet_ = wet;
        startedAt_ = now;
        playing_ = true;
    }

    void cancel() { playing_ = false; }

    bool active(uint32_t now) const {
        return playing_ && now - startedAt_ < (wet_ ? 3000u : 1250u);
    }

    bool wet() const { return wet_; }

    bool buzzerOn(uint32_t now) const {
        return active(now) && (wet_ || ((now - startedAt_) / 250u) % 2 == 0);
    }

private:
    uint32_t startedAt_ = 0;
    bool wet_ = false;
    bool playing_ = false;
};

} // namespace station
