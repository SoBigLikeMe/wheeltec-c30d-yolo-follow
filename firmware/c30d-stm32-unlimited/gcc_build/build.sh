#!/bin/bash
# GCC build attempt for the WHEELTEC C30D STM32F407 firmware (Keil -> arm-none-eabi-gcc port)
set -e
CC=/opt/homebrew/bin/arm-none-eabi-gcc
OBJCOPY=/opt/homebrew/bin/arm-none-eabi-objcopy
SIZE=/opt/homebrew/bin/arm-none-eabi-size
CFLAGS="-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -O2 -g -ffunction-sections -fdata-sections -fno-common -DSTM32F40_41xxx -DUSE_STDPERIPH_DRIVER -D__FPU_PRESENT=1 -D__TARGET_FPU_VFP -DARM_MATH_CM4 -DUSE_USB_OTG_FS -DSYSTEM_SUPPORT_OS=1"
INC="-I../CORE -I../SYSTEM/delay -I../SYSTEM/sys -I../SYSTEM/usart -I../USER -I../FWLIB/inc -I../FreeRTOS/include -I../FreeRTOS/portable/GCC/ARM_CM4F -I../BALANCE -I../HARDWARE -I../HARDWARE/MPU6050 -I../AutoRecharge -I../HARDWARE/ICM20948 -I../HARDWARE/USB/STM32_USB_Host_Library/Class/HID/Inc -I../HARDWARE/USB/STM32_USB_Host_Library/Core/Inc -I../HARDWARE/USB/USB_HOST/App -I../HARDWARE/USB/USB_HOST/Target"
