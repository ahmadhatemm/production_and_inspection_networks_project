# PC tests for ESP32 B. Needs gcc and make.
#   make -f test.mk          build and run the unit tests
#   make -f test.mk sim      build sim_b, ESP32 B on a PC (the gateway's end-to-end tests use it)
#
# cJSON is downloaded by the first ESP-IDF build. If you have it somewhere else: make -f test.mk CJSON=folder
CC      ?= gcc
CJSON   ?= ../managed_components/espressif__cjson/cJSON
CFLAGS  := -std=gnu11 -Wall -Wextra -Werror -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all -I$(CJSON)
LOGIC   := ../main/station.c $(CJSON)/cJSON.c

run: test_b
	./test_b

test_b: test_b.c $(LOGIC) $(wildcard ../main/*.h)
	$(CC) $(CFLAGS) -o $@ test_b.c $(LOGIC) -lm

sim: sim_b

sim_b: sim_b.c ../main/link.c $(LOGIC) $(wildcard ../main/*.h)
	$(CC) $(CFLAGS) -o $@ sim_b.c ../main/link.c $(LOGIC) -lm

clean:
	rm -f test_b sim_b
