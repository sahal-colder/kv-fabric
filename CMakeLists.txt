cmake_minimum_required(VERSION 3.18)
project(KVFabric LANGUAGES C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
include(GNUInstallDirs)
enable_testing()

option(MINIINFER_WITH_KVFABRIC "Build the shared KV cache service and clients" ON)
option(KVF_BUILD_LEGACY_PEER "Build legacy peer tools and regression tests" OFF)
set(MINIINFER_WITH_RDMA "AUTO" CACHE STRING "Cache transport rsockets support: AUTO, ON (probe), or OFF")
set_property(CACHE MINIINFER_WITH_RDMA PROPERTY STRINGS AUTO ON OFF)
option(MINIINFER_BUILD_STORAGE "Build the MiniInfer storage library" ON)
option(MINIINFER_BUILD_NANOVLLM "Build the standalone nano-vLLM engine" ON)
option(MINIINFER_BUILD_INTEGRATION "Build the MiniInfer inference CLI" ON)
option(KVF_SANITIZE "Enable address, undefined behavior and leak sanitizers" OFF)
option(MINIINFER_SANITIZE "Enable the same sanitizer build as KVF_SANITIZE" OFF)

if(MINIINFER_BUILD_INTEGRATION AND (NOT MINIINFER_BUILD_STORAGE OR NOT MINIINFER_BUILD_NANOVLLM))
    message(FATAL_ERROR "The MiniInfer CLI requires both the storage library and nano-vLLM")
endif()

if(KVF_SANITIZE OR MINIINFER_SANITIZE)
    add_compile_options(
        "$<$<COMPILE_LANGUAGE:C>:-fsanitize=address,undefined;-fno-omit-frame-pointer;-fno-pie>"
        "$<$<COMPILE_LANGUAGE:CUDA>:-Xcompiler=-fsanitize=address;-Xcompiler=-fsanitize=undefined;-Xcompiler=-fno-omit-frame-pointer;-Xcompiler=-fno-pie>")
    add_link_options(-fsanitize=address,undefined -no-pie)
endif()

option(MINIINFER_WITH_CUDA "Build the CUDA Runtime transfer backend" OFF)
option(NANO_WITH_CUDA "Enable the optional nano-vLLM CUDA inference kernels" OFF)
if((MINIINFER_BUILD_STORAGE AND MINIINFER_WITH_CUDA) OR (MINIINFER_BUILD_NANOVLLM AND NANO_WITH_CUDA)
   OR (MINIINFER_BUILD_INTEGRATION AND MINIINFER_BUILD_VLLM_BRIDGE AND MINIINFER_VLLM_CUDA))
    enable_language(CUDA)
endif()

if(MINIINFER_WITH_KVFABRIC OR MINIINFER_BUILD_STORAGE OR
   (MINIINFER_BUILD_NANOVLLM AND CMAKE_SYSTEM_NAME STREQUAL "Linux"))
    find_package(Threads REQUIRED)
endif()
if(MINIINFER_WITH_KVFABRIC)
    find_package(OpenSSL REQUIRED COMPONENTS Crypto)
    if(NOT MINIINFER_WITH_RDMA MATCHES "^(AUTO|ON|OFF)$")
        message(FATAL_ERROR "MINIINFER_WITH_RDMA must be AUTO, ON or OFF")
    endif()
    set(KVF_HAS_RSOCKETS 0)
    if(NOT MINIINFER_WITH_RDMA STREQUAL "OFF")
        find_path(KVF_RSOCKET_INCLUDE_DIR rdma/rsocket.h)
        find_library(KVF_RDMACM_LIBRARY rdmacm)
        find_library(KVF_IBVERBS_LIBRARY ibverbs)
        if(KVF_RSOCKET_INCLUDE_DIR AND KVF_RDMACM_LIBRARY AND KVF_IBVERBS_LIBRARY)
            include(CheckCSourceCompiles)
            include(CMakePushCheckState)
            cmake_push_check_state(RESET)
            set(CMAKE_REQUIRED_INCLUDES "${KVF_RSOCKET_INCLUDE_DIR}")
            set(CMAKE_REQUIRED_LIBRARIES "${KVF_RDMACM_LIBRARY}" "${KVF_IBVERBS_LIBRARY}")
            check_c_source_compiles([=[
                #include <rdma/rsocket.h>
                int main(void) {
                    struct ibv_device **devices = ibv_get_device_list(0);
                    if (devices) ibv_free_device_list(devices);
                    return rsocket(AF_INET, SOCK_STREAM, 0);
                }
            ]=] KVF_RSOCKETS_LINKS)
            cmake_pop_check_state()
            if(KVF_RSOCKETS_LINKS)
                set(KVF_HAS_RSOCKETS 1)
            endif()
        endif()
    endif()
    message(STATUS "KV-Fabric rsockets support: ${KVF_HAS_RSOCKETS} (MINIINFER_WITH_RDMA=${MINIINFER_WITH_RDMA})")
    add_subdirectory(src/control)
endif()
if(MINIINFER_BUILD_STORAGE)
    add_subdirectory(src/worker)
endif()
if(MINIINFER_BUILD_NANOVLLM)
    add_subdirectory(src/nanovllm)
endif()
if(MINIINFER_BUILD_INTEGRATION)
    add_subdirectory(src/integration)
endif()
