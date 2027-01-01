// Narrow ABI access to libyaml's document nodes, PCRE2 matches and Darwin argv[0].
#include <stdint.h>
#include <stdio.h>
#include <sys/stat.h>

uint32_t conductor_umask(uint32_t mode) { return umask(mode); }
#include <stdlib.h>
#include <string.h>
#include "yaml.h"
#define PCRE2_CODE_UNIT_WIDTH 8
#include "pcre2.h"

size_t conductor_program(uint8_t *dst, size_t capacity) {
    const char *name = getprogname();
    size_t n = strlen(name);
    if (n > capacity) return 0;
    memcpy(dst,name,n);
    return n;
}

uint64_t conductor_re(const uint8_t *pattern, size_t n) {
    int code;
    PCRE2_SIZE offset;
    return (uintptr_t)pcre2_compile(pattern,n,PCRE2_UTF | PCRE2_UCP,&code,&offset,NULL);
}
void conductor_free_re(uint64_t handle) { pcre2_code_free((void *)(uintptr_t)handle); }
int32_t conductor_match(uint64_t handle, const uint8_t *text, size_t n, size_t at,
                        uint64_t *begin, uint64_t *end) {
    pcre2_match_data *d = pcre2_match_data_create(1,NULL);
    if (!d) return -48;
    int rc = pcre2_match((void *)(uintptr_t)handle,text,n,at,0,d,NULL);
    if (rc >= 0) {
        PCRE2_SIZE *pos = pcre2_get_ovector_pointer(d);
        *begin = pos[0]; *end = pos[1];
    }
    pcre2_match_data_free(d);
    return rc;
}

uint64_t conductor_yaml(const uint8_t *src, size_t n, uint64_t *marks, size_t count, uint8_t *detail, size_t capacity) {
    yaml_parser_t parser;
    yaml_document_t *document = calloc(1,sizeof(*document));
    if (!document || !yaml_parser_initialize(&parser)) { free(document); return 0; }
    yaml_parser_set_input_string(&parser,src,n);
    if (!yaml_parser_load(&parser,document)) {
        if (count >= 5) {
            marks[0] = parser.problem_mark.line + 1;
            marks[1] = parser.problem_mark.column + 1;
            marks[2] = parser.context_mark.line + 1;
            marks[3] = parser.context_mark.column + 1;
            marks[4] = parser.error;
        }
        if (capacity) snprintf((char *)detail, capacity, "%s\n%s",
            parser.context ? parser.context : "", parser.problem ? parser.problem : "");
        free(document);
        document = NULL;
    } else if (!parser.stream_end_produced) {
        yaml_document_t extra;
        int ok = yaml_parser_load(&parser,&extra);
        if (!ok || yaml_document_get_root_node(&extra)) {
            if (count >= 5) {
                yaml_node_t *first = yaml_document_get_root_node(document);
                yaml_mark_t a = ok && first ? first->start_mark : parser.context_mark;
                yaml_mark_t b = ok ? extra.start_mark : parser.problem_mark;
                marks[0] = b.line + 1; marks[1] = b.column + 1;
                marks[2] = a.line + 1; marks[3] = a.column + 1;
                marks[4] = ok ? YAML_COMPOSER_ERROR : parser.error;
            }
            if (!ok && capacity) snprintf((char *)detail,capacity,"%s\n%s",
                parser.context ? parser.context : "", parser.problem ? parser.problem : "");
            yaml_document_delete(document);
            free(document);
            document = NULL;
        }
        if (ok) yaml_document_delete(&extra);
    }
    yaml_parser_delete(&parser);
    return (uintptr_t)document;
}
void conductor_free_yaml(uint64_t handle) {
    yaml_document_t *doc = (void *)(uintptr_t)handle;
    yaml_document_delete(doc);
    free(doc);
}
static yaml_node_t *node(uint64_t handle, uint64_t index) {
    return yaml_document_get_node((void *)(uintptr_t)handle, (int)index);
}
uint64_t conductor_node(uint64_t h, uint64_t i, uint64_t *count, uint64_t *style) {
    yaml_node_t *v = node(h,i);
    if (!v) return 0;
    switch (v->type) {
        case YAML_SCALAR_NODE:
            *style = v->data.scalar.style;
            *count = v->data.scalar.length;
            break;
        case YAML_SEQUENCE_NODE: *count = v->data.sequence.items.top-v->data.sequence.items.start; break;
        case YAML_MAPPING_NODE: *count = v->data.mapping.pairs.top-v->data.mapping.pairs.start; break;
        default: break;
    }
    return v->type;
}
size_t conductor_node_tag(uint64_t h, uint64_t i, uint8_t *dst, size_t capacity) {
    yaml_node_t *v = node(h,i);
    if (!v || !v->tag) return 0;
    size_t n = strlen((const char *)v->tag);
    if (n > capacity) return 0;
    memcpy(dst,v->tag,n);
    return n;
}
void conductor_scalar(uint64_t h, uint64_t i, uint8_t *dst, size_t len) {
    yaml_node_t *v = node(h,i);
    if (len && v && v->type == YAML_SCALAR_NODE && len == v->data.scalar.length)
        memcpy(dst,v->data.scalar.value,len);
}
uint64_t conductor_child(uint64_t h, uint64_t i, uint64_t j, uint64_t *key) {
    yaml_node_t *v = node(h,i);
    if (!v) return 0;
    if (v->type == YAML_SEQUENCE_NODE && j < (size_t)(v->data.sequence.items.top-v->data.sequence.items.start))
        return v->data.sequence.items.start[j];
    if (v->type == YAML_MAPPING_NODE && j < (size_t)(v->data.mapping.pairs.top-v->data.mapping.pairs.start)) {
        *key = v->data.mapping.pairs.start[j].key;
        return v->data.mapping.pairs.start[j].value;
    }
    return 0;
}

#include <mach-o/dyld.h>
size_t conductor_exe(uint8_t *dst, size_t cap) {
    uint32_t n = (uint32_t)cap;
    if (_NSGetExecutablePath((char *)dst, &n) != 0) return 0;
    return strlen((char *)dst);
}

#include <unistd.h>
#include <pwd.h>
size_t conductor_account_home(uint8_t *dst, size_t cap) {
    struct passwd record, *result = NULL;
    char buf[16384];
    if (getpwuid_r(getuid(), &record, buf, sizeof buf, &result) || !result || !result->pw_dir)
        return 0;
    size_t n = strlen(result->pw_dir);
    if (!n || n > cap) return 0;
    memcpy(dst, result->pw_dir, n);
    return n;
}

// Darwin's POSIX process ABI. Blood supplies complete argv, environment,
// signal set, deadlines and exit handling. No shell command construction.
#include <spawn.h>
#include <signal.h>
#include <sys/wait.h>
#include <errno.h>

static char **nul_vector(const uint8_t *raw, size_t size) {
    if (!size || raw[size-1]) return NULL;
    size_t count=0, offset=0;
    for(size_t i=0;i<size;i++) count+=!raw[i];
    char **items=calloc(count+1,sizeof(*items));
    if (!items) return NULL;
    for(size_t i=0;i<count;i++) {
        items[i]=(char *)raw+offset;
        offset+=strlen(items[i])+1;
    }
    return items;
}
int32_t conductor_spawn(const uint8_t *args,size_t n,const uint8_t *env,size_t m,uint8_t *error,size_t cap) {
    char **av=nul_vector(args,n),**ep=nul_vector(env,m);
    pid_t pid=0;
    int e=av && ep ? posix_spawnp(&pid,av[0],NULL,NULL,av,ep) : EINVAL;
    free(av); free(ep);
    if (e) return -(int32_t)strlcpy((char *)error,strerror(e),cap);
    return pid;
}
int32_t conductor_wait(int32_t pid,int32_t blocking,int32_t *status) {
    int w=0;
    pid_t r;
    do r=waitpid(pid,&w,blocking ? 0 : WNOHANG); while (r<0 && errno==EINTR);
    if (r>0) *status=WIFSIGNALED(w) ? -WTERMSIG(w) : WEXITSTATUS(w);
    return r;
}
static volatile sig_atomic_t relay_pid;
static struct sigaction saved[NSIG];
static void relay(int sig) {
    int old=errno;
    if (relay_pid>0) kill(relay_pid,sig);
    errno=old;
}
void conductor_forward(int32_t pid,int32_t sig) {
    if (sig<1 || sig>=NSIG) return;
    relay_pid=pid;
    if (pid>0) {
        struct sigaction sa={0};
        sigemptyset(&sa.sa_mask);
        sa.sa_handler=relay;
        sigaction(sig,&sa,&saved[sig]);
    } else sigaction(sig,&saved[sig],NULL);
}

// Darwin ICU C ABI. The caller selects normalization, folding and buffer limits.
extern const void *unorm2_getNFDInstance(int32_t *);
extern int32_t unorm2_normalize(const void *,const uint16_t *,int32_t,uint16_t *,int32_t,int32_t *);
extern int32_t u_strFoldCase(uint16_t *,int32_t,const uint16_t *,int32_t,uint32_t,int32_t *);
int32_t conductor_unicode(uint32_t op,const uint16_t *src,size_t n,uint16_t *dst,size_t cap) {
    if (n>INT32_MAX || cap>INT32_MAX) return -1;
    int32_t status=0;
    int32_t size=op==0 ? unorm2_normalize(unorm2_getNFDInstance(&status),src,n,dst,cap,&status)
                       : u_strFoldCase(dst,cap,src,n,0,&status);
    return status>0 ? -1 : size;
}

// Directory and filesystem ABI absent from the lossless descriptor interface.
// Return names as bytes, including dot entries. Blood validates and filters.
#include <dirent.h>
#include <sys/statvfs.h>
#include <fcntl.h>
#include <unistd.h>
uint64_t conductor_dir_start(int32_t fd) {
    int copy=openat(fd,".",O_DIRECTORY|O_RDONLY|O_CLOEXEC|O_NOFOLLOW);
    if (copy<0) return 0;
    DIR *d=fdopendir(copy);
    if (!d) close(copy);
    return (uintptr_t)d;
}
int32_t conductor_dir_next(uint64_t handle,uint8_t *buf,size_t cap) {
    errno=0;
    struct dirent *e=readdir((DIR *)(uintptr_t)handle);
    if (!e) return -errno;
    if (e->d_namlen>cap) return -ENAMETOOLONG;
    memcpy(buf,e->d_name,e->d_namlen);
    return e->d_namlen;
}
void conductor_dir_end(uint64_t handle) { closedir((DIR *)(uintptr_t)handle); }
int32_t conductor_pid(void) { return getpid(); }
int32_t conductor_space(int32_t fd,uint64_t *available,uint64_t *size) {
    struct statvfs stat;
    if (fstatvfs(fd,&stat)<0) return errno;
    *available=stat.f_bavail;
    *size=stat.f_frsize;
    return 0;
}
int32_t conductor_renameatx(int32_t src,const uint8_t *old,size_t n,int32_t dst,const uint8_t *new,size_t m,uint32_t flags) {
    if(n==0 || m==0 || old[n-1] || new[m-1] || memchr(old,0,n-1) || memchr(new,0,m-1)) return EINVAL;
    return renameatx_np(src,(const char *)old,dst,(const char *)new,flags)==0 ? 0 : errno;
}
int32_t conductor_captures(uint64_t handle,const uint8_t *text,size_t n,size_t at,uint64_t *indices,size_t capacity) {
    pcre2_match_data *d=pcre2_match_data_create(capacity/2,NULL);
    if (!d) return PCRE2_ERROR_NOMEMORY;
    int rc=pcre2_match((void *)(uintptr_t)handle,text,n,at,0,d,NULL);
    if (rc>0 && (size_t)rc<=capacity/2) memcpy(indices,pcre2_get_ovector_pointer(d),2*rc*sizeof(*indices));
    pcre2_match_data_free(d);
    return rc;
}

// Existing v9 snapshot digest format, streamed through system CommonCrypto.
#include <CommonCrypto/CommonDigest.h>
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
uint64_t conductor_sha1_init(void) {
    CC_SHA1_CTX *ctx=malloc(sizeof(*ctx));
    if(ctx) CC_SHA1_Init(ctx);
    return (uintptr_t)ctx;
}
void conductor_sha1_feed(uint64_t h,const uint8_t *src,size_t n) {
    CC_SHA1_Update((void *)(uintptr_t)h,src,(CC_LONG)n);
}
void conductor_sha1_finish(uint64_t h,uint8_t *dst,size_t n) {
    if(n==CC_SHA1_DIGEST_LENGTH) CC_SHA1_Final(dst,(void *)(uintptr_t)h);
    free((void *)(uintptr_t)h);
}
#pragma clang diagnostic pop

int32_t conductor_arm64_darwin(void) {
#if defined(__APPLE__) && defined(__arm64__)
    return 1;
#else
    return 0;
#endif
}

// Only the macOS ML ABI lives here. Load on demand so ordinary CLI calls
// never start the language runtime. No model downloading API is called.
#include <dlfcn.h>
typedef void *(*objc_send)(void *,void *);
uint64_t conductor_sentence(const uint8_t *bytes,size_t n,double *dst,size_t cap) {
    static void *framework;
    if (!framework) framework=dlopen("/System/Library/Frameworks/NaturalLanguage.framework/NaturalLanguage",RTLD_LOCAL|RTLD_LAZY);
    if (!framework || cap!=512 || !n || n>1024) return 0;
    void *(*cls)(const char *)=dlsym(framework,"objc_getClass");
    void *(*sel)(const char *)=dlsym(framework,"sel_registerName");
    objc_send send=(objc_send)dlsym(framework,"objc_msgSend");
    if (!cls || !sel || !send) return 0;
    void *pool=send(cls("NSAutoreleasePool"),sel("new"));
    void *(*one)(void *,void *,const void *)=(void *)send;
    void *lang=one(cls("NSString"),sel("stringWithUTF8String:"),"en");
    void *str=((void *(*)(void *,void *,const void *,size_t,size_t))send)(send(cls("NSString"),sel("alloc")),sel("initWithBytes:length:encoding:"),bytes,n,4UL);
    void *model=one(cls("NLEmbedding"),sel("sentenceEmbeddingForLanguage:"),lang);
    uint64_t revision=0;
    if (str && model && (uintptr_t)send(model,sel("dimension"))==cap) {
        float buf[512];
        if (((unsigned char (*)(void *,void *,float *,void *))send)(model,sel("getVector:forString:"),buf,str)) {
            for (size_t i=0;i<cap;++i) dst[i]=buf[i];
            revision=(uintptr_t)send(model,sel("revision"));
        }
    }
    send(str,sel("release"));
    send(pool,sel("drain"));
    return revision;
}
int32_t conductor_terminal_out(void) { return isatty(STDOUT_FILENO); }
