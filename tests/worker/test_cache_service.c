#define _POSIX_C_SOURCE 200809L
#include "kvfabric/cache_service.h"
#include <assert.h>
#include <fcntl.h>
#include <signal.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <sys/prctl.h>
#include <time.h>
#include <unistd.h>
enum { BYTES=4096, CAP=1048576 };
static char endpoint[64],directory[128],disk[256],config[256];
static const char *binary,*backend,*completion;
static kvf_hash space;
static kvf_uuid client;
static pid_t daemon_pid;
static FILE *daemon_log;
static void stop(void) {
    if(daemon_pid>0) { assert(!kill(daemon_pid,SIGTERM));int status;assert(waitpid(daemon_pid,&status,0)==daemon_pid);assert(WIFEXITED(status)&&!WEXITSTATUS(status));daemon_pid=0;fclose(daemon_log); }
}
static void start(void) {
    pid_t parent=getpid();int pipefd[2];assert(!pipe(pipefd));daemon_pid=fork();assert(daemon_pid>=0);
    if(!daemon_pid) {
        assert(!prctl(PR_SET_PDEATHSIG,SIGTERM));if(getppid()!=parent)_exit(101);
        close(pipefd[0]);assert(dup2(pipefd[1],STDOUT_FILENO)>=0);close(pipefd[1]);
        const char *target=!strcmp(backend,"spdk")?config:disk;
        execl(binary,binary,"--backend",backend,"--target",target,"--listen","127.0.0.1:0",
            "--completion-mode",completion,"--page-bytes","4096","--capacity","1048576","--depth","8","--io-workers","4",
            "--write-workers","1","--queue","4","--client-bytes","16384","--client-limit","2",
            "--bdev","CacheTest","--reactor-mask","0x1","--no-huge",(char *)NULL);_exit(100);
    }
    close(pipefd[1]);daemon_log=fdopen(pipefd[0],"r");assert(daemon_log);char line[1024];
    do { assert(fgets(line,sizeof(line),daemon_log)); }while(strncmp(line,"READY ",6));
    assert(sscanf(line,"READY %63s",endpoint)==1);
}
static kvf_hash key(unsigned n) { kvf_hash k;assert(kvf_hash_bytes(&n,sizeof(n),&k)==KVF_OK);return k; }
static void fill(void *p,unsigned n) { for(unsigned i=0;i<BYTES;++i)((unsigned char *)p)[i]=(unsigned char)(n*37+i*11); }
static kvf_status call(kvf_opcode op,kvf_hash *keys,unsigned count,void *data,size_t *matched) {
    return kvf_cache_call(endpoint,op,&client,&space,BYTES,keys,count,2000,data,matched);
}
static char *statistics(void) { static char buf[8192];size_t size;assert(kvf_cache_stats(endpoint,1000,buf,sizeof(buf)-1,&size)==KVF_OK);buf[size]=0;return buf; }
typedef struct { kvf_cache_client *session;kvf_hash *keys;unsigned char *expected; } session_test;
static void *session_reader(void *arg) {
    session_test *test=arg;unsigned char result[2*BYTES];
    for(unsigned i=0;i<25;++i) {
        assert(kvf_cache_client_call(test->session,KVF_CACHE_GET,&client,&space,BYTES,test->keys,2,2000,result,NULL)==KVF_OK);
        assert(!memcmp(result,test->expected,sizeof(result)));
    }
    return NULL;
}
int main(int argc,char **argv) {
    assert(argc==3 || argc==4);binary=argv[1];backend=argv[2];completion=argc==4?argv[3]:"auto";strcpy(directory,"/tmp/kvf-shared-test-XXXXXX");assert(mkdtemp(directory));
    snprintf(disk,sizeof(disk),"%s/ssd.bin",directory);snprintf(config,sizeof(config),"%s/spdk.json",directory);
    int fd=open(disk,O_CREAT|O_EXCL|O_RDWR,0600);assert(fd>=0);assert(!ftruncate(fd,CAP));
    FILE *cfg=fopen(config,"w");assert(cfg);
    fprintf(cfg,"{\"subsystems\":[{\"subsystem\":\"iobuf\",\"config\":[{\"method\":\"iobuf_set_options\",\"params\":{\"small_pool_count\":1024,\"large_pool_count\":64}}]},{\"subsystem\":\"bdev\",\"config\":[{\"method\":\"bdev_set_options\",\"params\":{\"bdev_io_pool_size\":256,\"bdev_io_cache_size\":32}},{\"method\":\"bdev_aio_create\",\"params\":{\"name\":\"CacheTest\",\"filename\":\"%s\",\"block_size\":4096}}]}]}",disk);assert(!fclose(cfg));
    assert(kvf_hash_bytes("model-layout-tenant",19,&space)==KVF_OK);assert(kvf_uuid_new(&client)==KVF_OK);
    start();char first_boot[128];snprintf(first_boot,sizeof(first_boot),"%.64s",statistics());
    kvf_hash keys[8];unsigned char data[8*BYTES],out[8*BYTES];
    for(unsigned i=0;i<8;++i){keys[i]=key(i);fill(data+i*BYTES,i);}
    pid_t producer=fork();assert(producer>=0);
    if(!producer){assert(kvf_uuid_new(&client)==KVF_OK);assert(call(KVF_CACHE_PUT,keys,4,data,NULL)==KVF_OK);_exit(0);}
    int status;assert(waitpid(producer,&status,0)==producer&&WIFEXITED(status)&&!WEXITSTATUS(status));
    size_t found=0;assert(call(KVF_CACHE_LOOKUP,keys,8,NULL,&found)==KVF_OK&&found==4);
    assert(call(KVF_CACHE_GET,keys,4,out,NULL)==KVF_OK&&!memcmp(data,out,4*BYTES));
    /* Reused sockets/buffers, concurrent callers sharing a bounded two-lane
     * pool, and a peer-expired idle connection must retain exact GET semantics. */
    kvf_cache_client *session=NULL;assert(kvf_cache_client_create(endpoint,3,2,&session)==KVF_OK);
    session_test test={session,keys,data};session_reader(&test);
    char client_json[4096];size_t client_size;
    assert(kvf_cache_client_stats(session,client_json,sizeof(client_json)-1,&client_size)==KVF_OK);client_json[client_size]=0;
    assert(strstr(client_json,"\"connections\":1,") && strstr(client_json,"\"allocations\":2,"));
    pthread_t threads[4];for(unsigned i=0;i<4;++i)assert(!pthread_create(&threads[i],NULL,session_reader,&test));
    for(unsigned i=0;i<4;++i)assert(!pthread_join(threads[i],NULL));
    nanosleep(&(struct timespec){.tv_nsec=50000000},NULL);session_reader(&test);
    /* A failed multi-page GET must not expose its successful first page. */
    kvf_hash partial[2]={keys[0],key(900000)};memset(out,123,2*BYTES);
    assert(kvf_cache_client_call(session,KVF_CACHE_GET,&client,&space,BYTES,partial,2,2000,out,NULL)==KVF_NOT_FOUND);
    for(unsigned i=0;i<2*BYTES;++i)assert(out[i]==123);
    kvf_cache_client_destroy(session);
    unsigned char old_record[8192];off_t old_offset=-1;
    for(off_t pos=0;pos<CAP;pos+=sizeof(old_record)) {
        assert(pread(fd,old_record,sizeof(old_record),pos)==sizeof(old_record));
        if(!memcmp(old_record,"MIFSSD3",8)&&!memcmp(old_record+4096,data,BYTES)){old_offset=pos;break;}
    }
    assert(old_offset>=0);
    assert(call(KVF_CACHE_PUT,keys,4,data,NULL)==KVF_OK);
    assert(strstr(statistics(),"\"written_pages\":4,")&&strstr(statistics(),"\"reused_pages\":4,"));
    data[0]^=1;assert(call(KVF_CACHE_PUT,keys,1,data,NULL)==KVF_CONFLICT);data[0]^=1;
    assert(call(KVF_CACHE_GET,keys,4,out,NULL)==KVF_OK&&!memcmp(data,out,4*BYTES));
    assert(call(KVF_CACHE_GET,keys,8,out,NULL)==KVF_LIMIT);assert(strstr(statistics(),"\"quota_rejected\":1,"));
    kvf_hash original=space;space=key(99999);memset(out,123,sizeof(out));
    assert(call(KVF_CACHE_GET,keys,1,out,NULL)==KVF_NOT_FOUND);for(unsigned i=0;i<sizeof(out);++i)assert(out[i]==123);space=original;
    pid_t readers[4];
    for(unsigned i=0;i<4;++i) {
        readers[i]=fork();assert(readers[i]>=0);
        if(!readers[i]) { assert(kvf_uuid_new(&client)==KVF_OK);
            for(unsigned j=0;j<50;++j){assert(call(KVF_CACHE_GET,keys,4,out,NULL)==KVF_OK);assert(!memcmp(data,out,4*BYTES));}_exit(0); }
    }
    for(unsigned i=0;i<4;++i){assert(waitpid(readers[i],&status,0)==readers[i]&&WIFEXITED(status)&&!WEXITSTATUS(status));}
    /* Reuse physical slots repeatedly, then corrupt a real aligned SSD record. */
    for(unsigned i=8;i<300;++i){kvf_hash k=key(i);fill(data,i);assert(call(KVF_CACHE_PUT,&k,1,data,NULL)==KVF_OK);}
    assert(call(KVF_CACHE_LOOKUP,keys,1,NULL,&found)==KVF_OK&&!found);
    kvf_hash last=key(299);fill(data,299);assert(call(KVF_CACHE_GET,&last,1,out,NULL)==KVF_OK&&!memcmp(data,out,BYTES));
    unsigned char record[8192];off_t corrupt=-1;
    for(off_t pos=0;pos<CAP;pos+=sizeof(record)) {
        assert(pread(fd,record,sizeof(record),pos)==sizeof(record));
        if(!memcmp(record,"MIFSSD3",8)&&!memcmp(record+4096,data,BYTES)){corrupt=pos+4096;break;}
    }
    assert(corrupt>=0);unsigned char byte=data[0]^1;assert(pwrite(fd,&byte,1,corrupt)==1);assert(!fsync(fd));
    memset(out,123,BYTES);assert(call(KVF_CACHE_GET,&last,1,out,NULL)==KVF_CRC);for(unsigned i=0;i<BYTES;++i)assert(out[i]==123);
    assert(call(KVF_CACHE_LOOKUP,&last,1,NULL,&found)==KVF_OK&&!found);
    assert(call(KVF_CACHE_PUT,&last,1,data,NULL)==KVF_OK);assert(call(KVF_CACHE_GET,&last,1,out,NULL)==KVF_OK&&!memcmp(data,out,BYTES));
    assert(strstr(statistics(),"\"crc_failures\":1,"));stop();
    /* A new service has a new boot and an empty in-memory catalog. */
    start();assert(strncmp(first_boot,statistics(),64));
    assert(call(KVF_CACHE_LOOKUP,&last,1,NULL,&found)==KVF_OK&&!found);
    assert(call(KVF_CACHE_PUT,&last,1,data,NULL)==KVF_OK);
    /* Reinstall an internally valid record from the previous service boot.
     * Its physical slot/generation can match a fresh backend allocation.
     * Header/payload CRC alone is insufficient: the boot version must reject it. */
    assert(pread(fd,record,sizeof(record),old_offset)==sizeof(record));
    assert(!memcmp(record+4096,data,BYTES));
    assert(pwrite(fd,old_record,sizeof(old_record),old_offset)==sizeof(old_record));assert(!fsync(fd));
    memset(out,123,BYTES);assert(call(KVF_CACHE_GET,&last,1,out,NULL)==KVF_CRC);
    for(unsigned i=0;i<BYTES;++i)assert(out[i]==123);
    assert(call(KVF_CACHE_LOOKUP,&last,1,NULL,&found)==KVF_OK&&!found);
    assert(call(KVF_CACHE_PUT,&last,1,data,NULL)==KVF_OK);
    assert(call(KVF_CACHE_GET,&last,1,out,NULL)==KVF_OK&&!memcmp(data,out,BYTES));
    for(unsigned i=0;i<4;++i) {
        readers[i]=fork();assert(readers[i]>=0);
        if(!readers[i]) {
            assert(kvf_uuid_new(&client)==KVF_OK);
            for(unsigned j=0;j<10000;++j) {
                kvf_status st=call(KVF_CACHE_GET,&last,1,out,NULL);
                if(st!=KVF_OK)break;
                assert(!memcmp(data,out,BYTES));
            }
            _exit(0);
        }
    }
    struct timespec pause={.tv_nsec=2000000};nanosleep(&pause,NULL);stop();
    for(unsigned i=0;i<4;++i)assert(waitpid(readers[i],&status,0)==readers[i]&&WIFEXITED(status)&&!WEXITSTATUS(status));
    /* A real asynchronous short read must notify its owner, drain the ticket
     * and return IO without modifying the caller. This is a private AIO file. */
    start();assert(call(KVF_CACHE_PUT,&last,1,data,NULL)==KVF_OK);
    assert(!ftruncate(fd,0));assert(!fsync(fd));memset(out,123,BYTES);
    assert(kvf_cache_client_create(endpoint,3,1,&session)==KVF_OK);
    assert(kvf_cache_client_call(session,KVF_CACHE_GET,&client,&space,BYTES,&last,1,2000,out,NULL)==KVF_IO);
    for(unsigned i=0;i<BYTES;++i)assert(out[i]==123);
    kvf_cache_client_destroy(session);stop();
    assert(!close(fd));assert(!unlink(config));assert(!unlink(disk));assert(!rmdir(directory));
    puts("shared cache: producer exit, 4 concurrent processes, isolation, immutable dedup, quotas, eviction, CRC and cold service restart PASS");return 0;
}
