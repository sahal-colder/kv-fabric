#ifndef TCP_URING_H
#define TCP_URING_H

#include <errno.h>
#include <liburing.h>

static inline int tcp_uring_submit(struct io_uring *ring) {
    while (io_uring_sq_ready(ring)) {
        int result = io_uring_submit(ring);
        if (result == -EINTR)
            continue;
        if (result <= 0)
            return result ? result : -EIO;
    }
    return 0;
}

#endif
