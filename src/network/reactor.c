/*
 * 网络层。epoll 就绪事件驱动 TCP 连接。
 * 循环拥有描述符和连接对象。Store 锁范围在命令执行层。
 */
#define _GNU_SOURCE
#include "kvs_network.h"
#include "kvs_protocol.h"
#include "kvs_runtime.h"
#include "tcp_reactor.h"

#include <errno.h>
#include <stdio.h>
#include <sys/socket.h>
#include <unistd.h>

static int service_client(int epoll, kvs_connection_t *conn, uint32_t events) {
	int writing = conn->wlength != 0;
	if (events & (EPOLLERR | EPOLLHUP))
		return -1;

	if (!writing && (events & EPOLLIN)) {
		if (kvs_connection_reserve_input(conn))
			return -1;
		ssize_t count = recv(conn->fd, conn->rbuffer + conn->rlength,
		                     conn->rsize - conn->rlength, 0);
		if (count < 0 && (errno == EAGAIN || errno == EINTR))
			return 0;
		if (count <= 0)
			return -1;
		conn->rlength += (size_t)count;
		if (kvs_protocol_process(conn))
			return -1;
	}

	if (conn->wlength) {
		ssize_t count = send(conn->fd, conn->wbuffer + conn->woffset,
		                     conn->wlength, MSG_NOSIGNAL);
		if (count < 0 && errno != EAGAIN && errno != EINTR)
			return -1;
		if (count == 0)
			return -1;
		if (count > 0) {
			conn->woffset += (size_t)count;
			conn->wlength -= (size_t)count;
		}
		if (!conn->wlength && (conn->close_after_write || kvs_protocol_process(conn)))
			return -1;
	}
	if (writing != (conn->wlength != 0))
		return tcp_reactor_watch(epoll, EPOLL_CTL_MOD, conn->fd, conn,
		                conn->wlength ? EPOLLOUT : EPOLLIN);
	return 0;
}

static int stopping(void *context) {
	(void)context;
	return atomic_load_explicit(&kvs_shutdown_requested, memory_order_relaxed);
}

static void accepted(void *context, int poller, int fd) {
	kvs_connection_t *conn = kvs_connection_add(context, fd);
	if (!conn) {
		close(fd);
		return;
	}
	if (tcp_reactor_watch(poller, EPOLL_CTL_ADD, fd, conn, EPOLLIN))
		kvs_connection_remove(conn);
}

static int ready(void *context, int poller, void *client, uint32_t events) {
	(void)context;
	kvs_connection_t *conn = client;
	if (!service_client(poller, conn, events))
		return 0;
	/* A replication worker can retain a duplicate of fd. */
	if (epoll_ctl(poller, EPOLL_CTL_DEL, conn->fd, NULL))
		return -1;
	kvs_connection_remove(conn);
	return 0;
}

int reactor_start_protocol(unsigned short port) {
	int listener = kvs_tcp_listen(port, SOCK_NONBLOCK);
	if (listener < 0) {
		perror("reactor listen");
		return -1;
	}
	kvs_connection_t *clients = NULL;
	const tcp_reactor_hooks hooks = {.stopping = stopping, .accepted = accepted, .ready = ready};
	int result = tcp_reactor_run(listener, -1, &hooks, &clients);
	if (result)
		perror("reactor");
	while (clients)
		kvs_connection_remove(clients);
	close(listener);
	return result;
}
