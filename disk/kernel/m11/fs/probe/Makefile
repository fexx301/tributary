KDIR ?= /lib/modules/$(shell uname -r)/build
TRIB_BUILD_ID ?= m11-probe-6.18.66-v1
PWD := $(shell pwd)

all:
	$(MAKE) -C $(KDIR) M=$(PWD) TRIB_BUILD_ID=$(TRIB_BUILD_ID) modules

clean:
	$(MAKE) -C $(KDIR) M=$(PWD) clean
