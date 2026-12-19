/* Loads the bundled SDL3 the way Rosemary does, by name through dlopen */
#include <dlfcn.h>
#include <stdio.h>

int main(void) {
    void *library = dlopen("libSDL3.dylib", RTLD_NOW);
    if (!library) {
        fprintf(stderr, "Bundled SDL3 could not load: %s\n", dlerror());
        return 1;
    }
    if (!dlsym(library, "SDL_GetVersion")) {
        fprintf(stderr, "Bundled SDL3 has no SDL_GetVersion symbol\n");
        return 2;
    }
    dlclose(library);
    return 0;
}
