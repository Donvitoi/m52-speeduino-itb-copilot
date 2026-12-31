// tools/macos_bluetooth_bridge/m52_bt_bridge.m
// Native macOS IOBluetooth.framework RFCOMM <-> 127.0.0.1 TCP bridge for Speeduino / TunerStudio.
//
// Why this exists:
// On macOS Sonoma (14.x), Apple's DriverKit IOUserBluetoothSerialDriver.dext (/dev/cu.<BT>)
// frequently leaves Classic SPP modules (HC-05 / HC-06) in a stale "black-hole" state where
// open() returns immediately without bringing up RFCOMM and reads time out with 0 bytes.
// Calling Apple's IOBluetooth.framework directly (openRFCOMMChannelSync) bypasses DriverKit,
// /dev/cu.*, JSSC, RXTX, and BlueCove completely, exposing a clean localhost TCP socket for
// TunerStudio's native "TCP/IP - WiFi driver" (127.0.0.1:2000).
//
// Safety invariant:
// - Binds strictly to 127.0.0.1 (loopback only).
// - 100% transparent byte pipe: never synthesizes, alters, or burns any ECU command.
// - On-demand RFCOMM: stays 100% idle (Bluetooth closed) when TunerStudio is not connected,
//   saving MacBook battery and allowing phones/tablets to connect when TunerStudio is closed.
//
// Build:
//   clang -O2 -Wall -Wextra -fobjc-arc -framework IOBluetooth -framework Foundation \
//         tools/macos_bluetooth_bridge/m52_bt_bridge.m -o m52_bt_bridge

#import <Foundation/Foundation.h>
#import <IOBluetooth/IOBluetooth.h>

#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

static volatile sig_atomic_t g_should_exit = 0;

static void handle_signal(int sig) {
    (void)sig;
    g_should_exit = 1;
}

static NSString *expand_tilde(NSString *path) {
    if (!path || path.length == 0) return path;
    return [path stringByExpandingTildeInPath];
}

static NSString *normalize_bt_addr(NSString *addr) {
    if (!addr) return nil;
    NSString *s = [[addr stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]] lowercaseString];
    s = [s stringByReplacingOccurrencesOfString:@":" withString:@"-"];
    return s;
}

static void log_line(const char *level, NSString *fmt, ...) NS_FORMAT_FUNCTION(2, 3);
static void log_line(const char *level, NSString *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    NSString *msg = [[NSString alloc] initWithFormat:fmt arguments:ap];
    va_end(ap);

    time_t now = time(NULL);
    struct tm tm_now;
    localtime_r(&now, &tm_now);
    char ts[32];
    strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &tm_now);
    fprintf(stdout, "[%s] [%s] %s\n", ts, level, msg.UTF8String);
    fflush(stdout);
}

@interface M52BTBridge : NSObject <IOBluetoothRFCOMMChannelDelegate>
@property (nonatomic, copy) NSString *targetName;
@property (nonatomic, copy) NSString *targetAddress;
@property (nonatomic, assign) BluetoothRFCOMMChannelID preferredChannel;
@property (nonatomic, assign) uint16_t tcpPort;
@property (nonatomic, assign) NSTimeInterval idleCloseSec;
@property (nonatomic, assign) NSTimeInterval failCooldownSec;
@property (nonatomic, copy) NSString *statusFile;
@property (nonatomic, assign) BOOL verbose;

@property (nonatomic, strong) IOBluetoothDevice *device;
@property (nonatomic, strong) IOBluetoothRFCOMMChannel *channel;
@property (nonatomic, assign) BluetoothRFCOMMChannelID activeChannelID;
@property (nonatomic, assign) uint16_t activeMTU;

@property (nonatomic, assign) int listenFd;
@property (nonatomic, assign) int clientFd;
@property (nonatomic, assign) uint64_t clientGen;
@property (nonatomic, assign) BOOL rfcommOpening;
@property (nonatomic, assign) NSTimeInterval lastFailMono;
@property (nonatomic, assign) NSTimeInterval lastDisconnectMono;
@property (nonatomic, strong) NSMutableData *pendingTx;
@property (nonatomic, assign) uint64_t pendingTxGen;
@property (nonatomic, assign) NSTimeInterval pendingTxMono;

@property (nonatomic, assign) uint64_t bytesRxFromECU;
@property (nonatomic, assign) uint64_t bytesTxToECU;
@property (nonatomic, assign) uint64_t rfcommConnectCount;
@property (nonatomic, assign) uint64_t rfcommDropCount;
@property (nonatomic, copy) NSString *stateStr;
@property (nonatomic, copy) NSString *lastErrorStr;
@property (nonatomic, strong) id<NSObject> latencyActivity;
@end

static NSTimeInterval mono_now(void) {
    return [[NSProcessInfo processInfo] systemUptime];
}

@implementation M52BTBridge {
    pthread_mutex_t _fdLock;
    pthread_t _acceptThread;
    BOOL _acceptThreadStarted;
}

- (instancetype)init {
    if ((self = [super init])) {
        _targetName = @"BMW328i";
        _targetAddress = nil;
        _preferredChannel = 0;
        _tcpPort = 2000;
        _idleCloseSec = 12.0;
        _failCooldownSec = 3.0;
        _statusFile = expand_tilde(@"~/.m52copilot/bt_bridge_status.json");
        _verbose = NO;
        _listenFd = -1;
        _clientFd = -1;
        _clientGen = 0;
        _activeMTU = 127;
        _pendingTx = [NSMutableData dataWithCapacity:1024];
        _stateStr = @"IDLE";
        _lastErrorStr = @"";
        pthread_mutex_init(&_fdLock, NULL);
    }
    return self;
}

- (void)dealloc {
    pthread_mutex_destroy(&_fdLock);
}

- (void)writeStatusFile {
    if (!self.statusFile || self.statusFile.length == 0) return;
    NSString *dir = [self.statusFile stringByDeletingLastPathComponent];
    [[NSFileManager defaultManager] createDirectoryAtPath:dir
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:nil];
    int rssi = (self.device && self.device.isConnected) ? (int)self.device.rawRSSI : 0;
    BOOL hasClient = NO;
    pthread_mutex_lock(&_fdLock);
    hasClient = (self.clientFd >= 0);
    pthread_mutex_unlock(&_fdLock);

    NSDictionary *payload = @{
        @"pid": @(getpid()),
        @"state": self.stateStr ?: @"IDLE",
        @"device_name": self.device.name ?: (self.targetName ?: @""),
        @"rfcomm_channel": @(self.activeChannelID),
        @"rfcomm_open": @(self.channel != nil && [self.channel isOpen]),
        @"rfcomm_mtu": @(self.activeMTU),
        @"rssi_dbm": @(rssi),
        @"tcp_host": @"127.0.0.1",
        @"tcp_port": @(self.tcpPort),
        @"tcp_client_connected": @(hasClient),
        @"bytes_tx": @(self.bytesTxToECU),
        @"bytes_rx": @(self.bytesRxFromECU),
        @"connect_count": @(self.rfcommConnectCount),
        @"drop_count": @(self.rfcommDropCount),
        @"last_error": self.lastErrorStr ?: @"",
        @"updated_epoch": @((long long)time(NULL)),
    };
    NSData *json = [NSJSONSerialization dataWithJSONObject:payload
                                                   options:NSJSONWritingPrettyPrinted
                                                     error:nil];
    if (!json) return;
    NSString *tmpPath = [self.statusFile stringByAppendingString:@".tmp"];
    if ([json writeToFile:tmpPath atomically:NO]) {
        rename(tmpPath.UTF8String, self.statusFile.UTF8String);
    }
}

- (void)beginLowLatencyActivityIfNeeded {
    if (!self.latencyActivity) {
        self.latencyActivity = [[NSProcessInfo processInfo]
            beginActivityWithOptions:(NSActivityUserInitiatedAllowingIdleSystemSleep | NSActivityLatencyCritical)
                              reason:@"Speeduino Bluetooth RFCOMM bridge active"];
    }
}

- (void)endLowLatencyActivityIfNeeded {
    if (self.latencyActivity) {
        [[NSProcessInfo processInfo] endActivity:self.latencyActivity];
        self.latencyActivity = nil;
    }
}

- (IOBluetoothDevice *)resolvePairedDevice {
    if (self.targetAddress && self.targetAddress.length > 0) {
        NSString *norm = normalize_bt_addr(self.targetAddress);
        IOBluetoothDevice *d = [IOBluetoothDevice deviceWithAddressString:norm];
        if (d) return d;
    }
    NSArray *paired = [IOBluetoothDevice pairedDevices];
    NSString *needle = [self.targetName lowercaseString];
    IOBluetoothDevice *prefixMatch = nil;
    for (IOBluetoothDevice *d in paired) {
        NSString *dn = [d.name lowercaseString];
        if (!dn) continue;
        if ([dn isEqualToString:needle]) return d;
        if (!prefixMatch && [dn hasPrefix:needle]) prefixMatch = d;
    }
    return prefixMatch;
}

- (BluetoothRFCOMMChannelID)resolveRFCOMMChannelForDevice:(IOBluetoothDevice *)dev {
    if (self.preferredChannel > 0) return self.preferredChannel;
    NSArray *svcs = dev.services;
    for (IOBluetoothSDPServiceRecord *rec in svcs) {
        BluetoothRFCOMMChannelID cid = 0;
        if ([rec getRFCOMMChannelID:&cid] == kIOReturnSuccess && cid > 0) {
            return cid;
        }
    }
    return 1; // Standard HC-05 / HC-06 SPP channel
}

- (void)closeCurrentTCPClientWithReason:(NSString *)reason {
    int fdToShutdown = -1;
    pthread_mutex_lock(&_fdLock);
    if (self.clientFd >= 0) {
        fdToShutdown = self.clientFd;
        self.clientFd = -1;
        self.clientGen++;
    }
    pthread_mutex_unlock(&_fdLock);

    if (fdToShutdown >= 0) {
        // Wake client_reader_main, which is the sole owner responsible for close(fd).
        shutdown(fdToShutdown, SHUT_RDWR);
        self.lastDisconnectMono = mono_now();
        [self.pendingTx setLength:0];
        self.pendingTxGen = 0;
        if (reason) {
            log_line("INFO", @"TCP client closed (%@).", reason);
        }
        [self writeStatusFile];
    }
}

- (void)closeRFCOMMWithReason:(NSString *)reason countDrop:(BOOL)countDrop {
    IOBluetoothRFCOMMChannel *ch = self.channel;
    IOBluetoothDevice *dev = self.device;
    self.channel = nil;
    self.rfcommOpening = NO;
    [self.pendingTx setLength:0];

    if (ch) {
        [ch setDelegate:nil];
        if ([ch isOpen]) {
            [ch closeChannel];
        }
    }
    if (dev && dev.isConnected) {
        [dev closeConnection];
    }
    if (countDrop) {
        self.rfcommDropCount++;
    }
    [self endLowLatencyActivityIfNeeded];
    self.stateStr = @"IDLE";
    if (reason) {
        log_line("INFO", @"RFCOMM closed (%@).", reason);
    }
    [self writeStatusFile];
}

- (BOOL)sendAllToActiveTCP:(const uint8_t *)bytes length:(size_t)len {
    BOOL ok = YES;
    BOOL drop = NO;
    int err = 0;
    pthread_mutex_lock(&_fdLock);
    int fd = self.clientFd;
    if (fd < 0) {
        pthread_mutex_unlock(&_fdLock);
        return NO;
    }
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = send(fd, bytes + sent, len - sent, MSG_DONTWAIT);
        if (n > 0) {
            sent += (size_t)n;
        } else if (n < 0 && errno == EINTR) {
            continue;
        } else {
            err = errno;
            ok = NO;
            drop = YES;
            break;
        }
    }
    pthread_mutex_unlock(&_fdLock);

    if (drop) {
        log_line("WARN", @"TCP send error (%s); dropping client.", strerror(err));
        [self closeCurrentTCPClientWithReason:@"tcp write error"];
    }
    return ok;
}

- (void)writeBytesToRFCOMM:(NSData *)data forGen:(uint64_t)gen {
    if (!data || data.length == 0) return;

    if (self.channel && [self.channel isOpen]) {
        const uint8_t *ptr = (const uint8_t *)data.bytes;
        size_t total = data.length;
        size_t offset = 0;
        uint16_t mtu = self.activeMTU > 0 ? self.activeMTU : 127;

        while (offset < total) {
            uint16_t chunk = (uint16_t)((total - offset > mtu) ? mtu : (total - offset));
            IOReturn wr = [self.channel writeSync:(void *)(ptr + offset) length:chunk];
            if (wr != kIOReturnSuccess) {
                self.lastErrorStr = [NSString stringWithFormat:@"RFCOMM writeSync error 0x%x", (unsigned)wr];
                log_line("WARN", @"%@", self.lastErrorStr);
                [self closeRFCOMMWithReason:@"write error" countDrop:YES];
                [self closeCurrentTCPClientWithReason:@"rfcomm write error"];
                return;
            }
            offset += chunk;
            self.bytesTxToECU += chunk;
        }
        return;
    }

    if (self.rfcommOpening) {
        if (self.pendingTxGen != gen) {
            [self.pendingTx setLength:0];
            self.pendingTxGen = gen;
        }
        if (self.pendingTx.length + data.length <= 2048) {
            [self.pendingTx appendData:data];
            self.pendingTxMono = mono_now();
        }
    }
}

- (void)ensureRFCOMMOpenForClientGen:(uint64_t)gen {
    // Runs on Main Thread (NSRunLoop).
    if (g_should_exit) return;

    pthread_mutex_lock(&_fdLock);
    BOOL stillCurrent = (self.clientFd >= 0 && self.clientGen == gen);
    pthread_mutex_unlock(&_fdLock);
    if (!stillCurrent) return;

    if (self.channel && [self.channel isOpen]) {
        [self beginLowLatencyActivityIfNeeded];
        self.stateStr = @"CONNECTED";
        [self writeStatusFile];
        return;
    }

    if (self.rfcommOpening) return;

    NSTimeInterval now = mono_now();
    if (self.lastFailMono > 0 && (now - self.lastFailMono) < self.failCooldownSec) {
        self.stateStr = @"UNREACHABLE";
        self.lastErrorStr = @"Bluetooth cooldown (ECU off or out of range)";
        [self writeStatusFile];
        [self closeCurrentTCPClientWithReason:@"bt cooldown"];
        return;
    }

    if (!self.device || !self.device.isPaired) {
        self.device = [self resolvePairedDevice];
        self.activeChannelID = 0;
    }
    IOBluetoothDevice *dev = self.device;
    if (!dev) {
        self.lastFailMono = mono_now();
        self.stateStr = @"UNREACHABLE";
        self.lastErrorStr = [NSString stringWithFormat:@"Paired Bluetooth device '%@' not found", self.targetName];
        log_line("ERROR", @"%@", self.lastErrorStr);
        [self writeStatusFile];
        [self closeCurrentTCPClientWithReason:@"device not paired"];
        return;
    }

    BluetoothRFCOMMChannelID cid = self.activeChannelID > 0
        ? self.activeChannelID
        : [self resolveRFCOMMChannelForDevice:dev];
    self.activeChannelID = cid;
    self.rfcommOpening = YES;
    self.stateStr = @"CONNECTING";
    self.lastErrorStr = @"";
    [self writeStatusFile];

    log_line("INFO", @"Opening RFCOMM ch=%u to '%@'...", cid, dev.name ?: self.targetName);
    NSTimeInterval t0 = mono_now();
    IOBluetoothRFCOMMChannel *ch = nil;
    IOReturn st = [dev openRFCOMMChannelSync:&ch withChannelID:cid delegate:self];
    double openMs = (mono_now() - t0) * 1000.0;
    self.rfcommOpening = NO;

    if (st != kIOReturnSuccess || !ch || ![ch isOpen]) {
        self.lastFailMono = mono_now();
        self.stateStr = @"UNREACHABLE";
        self.lastErrorStr = [NSString stringWithFormat:@"openRFCOMMChannelSync failed (0x%x) in %.0f ms", (unsigned)st, openMs];
        log_line("WARN", @"%@ (ECU off, out of range, or phone connected?)", self.lastErrorStr);
        if (ch) {
            [ch setDelegate:nil];
            [ch closeChannel];
        }
        if (dev.isConnected) {
            [dev closeConnection];
        }
        [self writeStatusFile];
        [self closeCurrentTCPClientWithReason:@"rfcomm open failed"];
        return;
    }

    self.channel = ch;
    self.activeMTU = [ch getMTU];
    if (self.activeMTU == 0) self.activeMTU = 127;
    self.rfcommConnectCount++;
    self.lastFailMono = 0;
    self.stateStr = @"CONNECTED";
    self.lastErrorStr = @"";
    [self beginLowLatencyActivityIfNeeded];

    log_line("INFO", @"RFCOMM CONNECTED to '%@' ch=%u in %.0f ms (MTU=%u, RSSI=%d dBm).",
             dev.name ?: self.targetName, cid, openMs, self.activeMTU, (int)dev.rawRSSI);
    [self writeStatusFile];

    // Flush buffered TX if the active TCP client matches pendingTxGen and is still open.
    pthread_mutex_lock(&_fdLock);
    BOOL hasActive = (self.clientFd >= 0);
    uint64_t curGen = self.clientGen;
    pthread_mutex_unlock(&_fdLock);

    if (hasActive && self.pendingTx.length > 0 && self.pendingTxGen == curGen &&
        (mono_now() - self.pendingTxMono) < 5.0) {
        NSData *queued = [self.pendingTx copy];
        [self.pendingTx setLength:0];
        self.pendingTxGen = 0;
        [self writeBytesToRFCOMM:queued forGen:curGen];
    } else {
        [self.pendingTx setLength:0];
        self.pendingTxGen = 0;
    }
}

#pragma mark - IOBluetoothRFCOMMChannelDelegate

- (void)rfcommChannelData:(IOBluetoothRFCOMMChannel *)rfcommChannel
                     data:(void *)dataPointer
                   length:(size_t)dataLength {
    (void)rfcommChannel;
    if (!dataPointer || dataLength == 0) return;
    self.bytesRxFromECU += dataLength;
    [self sendAllToActiveTCP:(const uint8_t *)dataPointer length:dataLength];
}

- (void)rfcommChannelClosed:(IOBluetoothRFCOMMChannel *)rfcommChannel {
    if (rfcommChannel != self.channel) return;
    self.lastErrorStr = @"RFCOMM channel closed by peer/OS";
    log_line("WARN", @"RFCOMM channel closed by ECU/macOS.");
    [self closeRFCOMMWithReason:@"peer closed" countDrop:YES];
    [self closeCurrentTCPClientWithReason:@"rfcomm closed"];
}

- (void)rfcommChannelOpenComplete:(IOBluetoothRFCOMMChannel *)rfcommChannel status:(IOReturn)error {
    (void)rfcommChannel;
    if (self.verbose) {
        log_line("DEBUG", @"rfcommChannelOpenComplete status=0x%x", (unsigned)error);
    }
}

#pragma mark - Idle & Health Timer (Main RunLoop)

- (void)onHousekeepingTimer:(NSTimer *)timer {
    (void)timer;
    if (g_should_exit) {
        [self shutdownAll];
        CFRunLoopStop(CFRunLoopGetMain());
        return;
    }

    pthread_mutex_lock(&_fdLock);
    BOOL hasClient = (self.clientFd >= 0);
    pthread_mutex_unlock(&_fdLock);

    if (!hasClient && self.channel && !self.rfcommOpening) {
        if (self.lastDisconnectMono > 0 && (mono_now() - self.lastDisconnectMono) >= self.idleCloseSec) {
            [self closeRFCOMMWithReason:[NSString stringWithFormat:@"idle %.0fs", self.idleCloseSec] countDrop:NO];
        }
    } else if (hasClient && self.channel && [self.channel isOpen]) {
        // Refresh RSSI/byte counters periodically while connected.
        static int tick = 0;
        if ((++tick % 5) == 0) {
            [self writeStatusFile];
        }
    }
}

#pragma mark - TCP Server & Reader Thread

- (void)handleIncomingTxFromMain:(NSDictionary *)msg {
    int fd = [msg[@"fd"] intValue];
    uint64_t gen = [msg[@"gen"] unsignedLongLongValue];
    NSData *chunk = msg[@"data"];
    pthread_mutex_lock(&_fdLock);
    BOOL active = (self.clientFd == fd && self.clientGen == gen);
    pthread_mutex_unlock(&_fdLock);
    if (active) {
        [self writeBytesToRFCOMM:chunk forGen:gen];
    }
}

- (void)handleClientConnectedOnMain:(NSNumber *)genNum {
    [self ensureRFCOMMOpenForClientGen:[genNum unsignedLongLongValue]];
}

- (void)handleClientDisconnectedOnMain:(id)unused {
    (void)unused;
    self.lastDisconnectMono = mono_now();
    [self.pendingTx setLength:0];
    self.pendingTxGen = 0;
    log_line("INFO", @"TCP client disconnected.");
    [self writeStatusFile];
}

typedef struct {
    __unsafe_unretained M52BTBridge *bridge;
    int fd;
    uint64_t gen;
} ClientReadCtx;

static void *client_reader_main(void *arg) {
    @autoreleasepool {
        ClientReadCtx *ctx = (ClientReadCtx *)arg;
        M52BTBridge *bridge = ctx->bridge;
        int fd = ctx->fd;
        uint64_t gen = ctx->gen;
        free(ctx);

        uint8_t buf[1024];
        while (!g_should_exit) {
            ssize_t n = recv(fd, buf, sizeof(buf), 0);
            if (n > 0) {
                NSData *chunk = [NSData dataWithBytes:buf length:(NSUInteger)n];
                NSDictionary *msg = @{@"fd": @(fd), @"gen": @(gen), @"data": chunk};
                [bridge performSelectorOnMainThread:@selector(handleIncomingTxFromMain:)
                                         withObject:msg
                                      waitUntilDone:NO];
            } else if (n == 0) {
                break; // Peer closed cleanly
            } else {
                if (errno == EINTR) continue;
                if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    pthread_mutex_lock(&bridge->_fdLock);
                    BOOL active = (bridge.clientFd == fd && bridge.clientGen == gen);
                    pthread_mutex_unlock(&bridge->_fdLock);
                    if (!active) break;
                    continue;
                }
                break;
            }
        }

        // Clear active slot under lock before closing fd (prevents fd-reuse race).
        BOOL wasActive = NO;
        pthread_mutex_lock(&bridge->_fdLock);
        if (bridge.clientFd == fd && bridge.clientGen == gen) {
            bridge.clientFd = -1;
            bridge.clientGen++;
            wasActive = YES;
        }
        pthread_mutex_unlock(&bridge->_fdLock);

        close(fd);

        if (wasActive) {
            [bridge performSelectorOnMainThread:@selector(handleClientDisconnectedOnMain:)
                                     withObject:nil
                                  waitUntilDone:NO];
        }
    }
    return NULL;
}

static void *tcp_accept_main(void *arg) {
    @autoreleasepool {
        M52BTBridge *bridge = (__bridge M52BTBridge *)arg;
        while (!g_should_exit) {
            struct sockaddr_in peer;
            socklen_t peerLen = sizeof(peer);
            int cfd = accept(bridge.listenFd, (struct sockaddr *)&peer, &peerLen);
            if (cfd < 0) {
                if (errno == EINTR) continue;
                if (g_should_exit) break;
                usleep(50000);
                continue;
            }

            int one = 1;
            setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
            setsockopt(cfd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
            struct timeval tv;
            tv.tv_sec = 0;
            tv.tv_usec = 250000; // 250 ms poll for clean shutdown
            setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
            struct timeval stv;
            stv.tv_sec = 1;
            stv.tv_usec = 0;
            setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &stv, sizeof(stv));

            int oldFd = -1;
            uint64_t newGen = 0;
            pthread_mutex_lock(&bridge->_fdLock);
            oldFd = bridge.clientFd;
            bridge.clientFd = cfd;
            bridge.clientGen++;
            newGen = bridge.clientGen;
            pthread_mutex_unlock(&bridge->_fdLock);

            if (oldFd >= 0) {
                // Wake old reader thread; it owns close(oldFd).
                shutdown(oldFd, SHUT_RDWR);
                log_line("INFO", @"Replaced previous TCP client connection.");
            }

            char ipStr[INET_ADDRSTRLEN] = "127.0.0.1";
            inet_ntop(AF_INET, &peer.sin_addr, ipStr, sizeof(ipStr));
            log_line("INFO", @"TCP client connected from %s:%u (gen=%llu).",
                     ipStr, ntohs(peer.sin_port), (unsigned long long)newGen);

            ClientReadCtx *rctx = (ClientReadCtx *)malloc(sizeof(ClientReadCtx));
            rctx->bridge = bridge;
            rctx->fd = cfd;
            rctx->gen = newGen;
            pthread_t rtid;
            pthread_attr_t attr;
            pthread_attr_init(&attr);
            pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
            if (pthread_create(&rtid, &attr, client_reader_main, rctx) != 0) {
                free(rctx);
                shutdown(cfd, SHUT_RDWR);
                close(cfd);
            }
            pthread_attr_destroy(&attr);

            [bridge performSelectorOnMainThread:@selector(handleClientConnectedOnMain:)
                                     withObject:@(newGen)
                                  waitUntilDone:NO];
        }
    }
    return NULL;
}

- (BOOL)startTCPServer {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        log_line("ERROR", @"socket() failed: %s", strerror(errno));
        return NO;
    }
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(self.tcpPort);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK); // Strictly 127.0.0.1

    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        log_line("ERROR", @"bind(127.0.0.1:%u) failed: %s", self.tcpPort, strerror(errno));
        close(fd);
        return NO;
    }
    if (listen(fd, 4) < 0) {
        log_line("ERROR", @"listen() failed: %s", strerror(errno));
        close(fd);
        return NO;
    }
    self.listenFd = fd;

    if (pthread_create(&_acceptThread, NULL, tcp_accept_main, (__bridge void *)self) != 0) {
        log_line("ERROR", @"pthread_create(accept) failed.");
        close(fd);
        self.listenFd = -1;
        return NO;
    }
    _acceptThreadStarted = YES;
    return YES;
}

- (void)shutdownAll {
    if (self.listenFd >= 0) {
        int lfd = self.listenFd;
        self.listenFd = -1;
        shutdown(lfd, SHUT_RDWR);
        close(lfd);
    }
    [self closeCurrentTCPClientWithReason:@"daemon shutdown"];
    [self closeRFCOMMWithReason:@"daemon shutdown" countDrop:NO];
    if (_acceptThreadStarted) {
        pthread_join(_acceptThread, NULL);
        _acceptThreadStarted = NO;
    }
}

@end

static void load_config_file(M52BTBridge *bridge, NSString *path) {
    NSString *content = [NSString stringWithContentsOfFile:expand_tilde(path)
                                                  encoding:NSUTF8StringEncoding
                                                     error:nil];
    if (!content) return;
    for (NSString *rawLine in [content componentsSeparatedByCharactersInSet:[NSCharacterSet newlineCharacterSet]]) {
        NSString *line = [rawLine stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
        if (line.length == 0 || [line hasPrefix:@"#"]) continue;
        NSRange eq = [line rangeOfString:@"="];
        if (eq.location == NSNotFound) continue;
        NSString *k = [[line substringToIndex:eq.location] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
        NSString *v = [[line substringFromIndex:eq.location + 1] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
        if ([k isEqualToString:@"DEVICE_NAME"] && v.length > 0) bridge.targetName = v;
        else if ([k isEqualToString:@"DEVICE_ADDRESS"] && v.length > 0) bridge.targetAddress = v;
        else if ([k isEqualToString:@"RFCOMM_CHANNEL"]) bridge.preferredChannel = (BluetoothRFCOMMChannelID)[v intValue];
        else if ([k isEqualToString:@"TCP_PORT"]) bridge.tcpPort = (uint16_t)[v intValue];
        else if ([k isEqualToString:@"IDLE_CLOSE_SEC"]) bridge.idleCloseSec = [v doubleValue];
        else if ([k isEqualToString:@"FAIL_COOLDOWN_SEC"]) bridge.failCooldownSec = [v doubleValue];
    }
}

static void print_usage(const char *prog) {
    fprintf(stderr,
            "Usage: %s [options]\n"
            "  --name <name>           Paired Bluetooth device name (default: BMW328i)\n"
            "  --address <XX-XX-...>   Explicit Bluetooth address (optional)\n"
            "  --channel <1..30>       RFCOMM channel (default: 0 = auto from SDP, fallback 1)\n"
            "  --port <port>           Localhost TCP port (default: 2000)\n"
            "  --idle-close <sec>      Close RFCOMM after TCP idle seconds (default: 12)\n"
            "  --fail-cooldown <sec>   Cooldown seconds after failed BT page (default: 3)\n"
            "  --config <path>         Optional KEY=VALUE config (default: ~/.m52_bt_bridge.conf)\n"
            "  --status-file <path>    JSON status path (default: ~/.m52copilot/bt_bridge_status.json)\n"
            "  --list-paired           List paired Bluetooth devices and exit\n"
            "  --verbose               Verbose logs\n",
            prog);
}

int main(int argc, char *argv[]) {
    @autoreleasepool {
        signal(SIGPIPE, SIG_IGN);
        signal(SIGINT, handle_signal);
        signal(SIGTERM, handle_signal);

        M52BTBridge *bridge = [[M52BTBridge alloc] init];
        NSString *configPath = @"~/.m52_bt_bridge.conf";
        BOOL listPaired = NO;

        // Pre-scan --config so CLI args override config file.
        for (int i = 1; i < argc; i++) {
            if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) {
                configPath = [NSString stringWithUTF8String:argv[++i]];
            }
        }
        load_config_file(bridge, configPath);

        for (int i = 1; i < argc; i++) {
            if (strcmp(argv[i], "--name") == 0 && i + 1 < argc) {
                bridge.targetName = [NSString stringWithUTF8String:argv[++i]];
            } else if (strcmp(argv[i], "--address") == 0 && i + 1 < argc) {
                bridge.targetAddress = [NSString stringWithUTF8String:argv[++i]];
            } else if (strcmp(argv[i], "--channel") == 0 && i + 1 < argc) {
                bridge.preferredChannel = (BluetoothRFCOMMChannelID)atoi(argv[++i]);
            } else if (strcmp(argv[i], "--port") == 0 && i + 1 < argc) {
                bridge.tcpPort = (uint16_t)atoi(argv[++i]);
            } else if (strcmp(argv[i], "--idle-close") == 0 && i + 1 < argc) {
                bridge.idleCloseSec = atof(argv[++i]);
            } else if (strcmp(argv[i], "--fail-cooldown") == 0 && i + 1 < argc) {
                bridge.failCooldownSec = atof(argv[++i]);
            } else if (strcmp(argv[i], "--status-file") == 0 && i + 1 < argc) {
                bridge.statusFile = expand_tilde([NSString stringWithUTF8String:argv[++i]]);
            } else if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) {
                i++;
            } else if (strcmp(argv[i], "--list-paired") == 0) {
                listPaired = YES;
            } else if (strcmp(argv[i], "--verbose") == 0) {
                bridge.verbose = YES;
            } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
                print_usage(argv[0]);
                return 0;
            } else {
                fprintf(stderr, "Unknown argument: %s\n", argv[i]);
                print_usage(argv[0]);
                return 2;
            }
        }

        if (listPaired) {
            NSArray *paired = [IOBluetoothDevice pairedDevices];
            printf("Paired Bluetooth devices (%lu):\n", (unsigned long)paired.count);
            for (IOBluetoothDevice *d in paired) {
                BluetoothRFCOMMChannelID cid = 0;
                for (IOBluetoothSDPServiceRecord *rec in d.services) {
                    if ([rec getRFCOMMChannelID:&cid] == kIOReturnSuccess && cid > 0) break;
                }
                printf("  - %-28s  addr=%s  connected=%d  rfcomm_ch=%u\n",
                       d.name ? d.name.UTF8String : "(unnamed)",
                       d.addressString ? d.addressString.UTF8String : "?",
                       d.isConnected, cid);
            }
            return 0;
        }

        if (![bridge startTCPServer]) {
            return 1;
        }

        // Pre-resolve paired Bluetooth device & SDP RFCOMM channel at startup
        // so the very first TCP connect initiates RFCOMM with 0 ms lookup delay.
        IOBluetoothDevice *initialDev = [bridge resolvePairedDevice];
        if (initialDev) {
            bridge.device = initialDev;
            bridge.activeChannelID = [bridge resolveRFCOMMChannelForDevice:initialDev];
            log_line("INFO", @"m52_bt_bridge ready on 127.0.0.1:%u -> Bluetooth '%@' (ch=%u, idleClose=%.0fs, failCooldown=%.0fs).",
                     bridge.tcpPort, initialDev.name ?: bridge.targetName,
                     bridge.activeChannelID, bridge.idleCloseSec, bridge.failCooldownSec);
        } else {
            log_line("WARN", @"m52_bt_bridge ready on 127.0.0.1:%u -> Bluetooth '%@' not yet paired (will retry on connect).",
                     bridge.tcpPort, bridge.targetName);
        }
        [bridge writeStatusFile];

        NSTimer *timer = [NSTimer scheduledTimerWithTimeInterval:1.0
                                                          target:bridge
                                                        selector:@selector(onHousekeepingTimer:)
                                                        userInfo:nil
                                                         repeats:YES];
        (void)timer;

        while (!g_should_exit) {
            @autoreleasepool {
                [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                                         beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.5]];
            }
        }

        [bridge shutdownAll];
        log_line("INFO", @"m52_bt_bridge exited cleanly.");
    }
    return 0;
}
