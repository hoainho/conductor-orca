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
