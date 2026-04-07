#!/usr/bin/env bash

sudo ip link set can0 type can bitrate 500000 sample-point 0.80 dbitrate 2000000 dsample-point 0.80 fd on
sudo ip link set up can0

sudo ip link set can1 type can bitrate 500000 sample-point 0.80 dbitrate 2000000 dsample-point 0.80 fd on
sudo ip link set up can1
