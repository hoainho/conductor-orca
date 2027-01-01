// A metadata query only. No VM, restore image download or disk is created.
#import <Foundation/Foundation.h>
#import <Virtualization/Virtualization.h>
int main(void) {
    @autoreleasepool {
        if (!VZVirtualMachine.supported) return 2;
        puts("VZVirtualMachine.supported=yes");
        [VZMacOSRestoreImage fetchLatestSupportedWithCompletionHandler:^(VZMacOSRestoreImage *image, NSError *error) {
            if (!image) {
                fprintf(stderr,"catalog error %s %ld\n",error.domain.UTF8String,(long)error.code);
                exit(3);
            }
            VZMacOSConfigurationRequirements *limits=image.mostFeaturefulSupportedConfiguration;
            printf("config=%d scheme=%s domain=%s\n",limits!=nil,image.URL.scheme.UTF8String,image.URL.host.UTF8String);
            if (!limits || ![image.URL.scheme isEqual:@"https"] ||
                !([image.URL.host hasSuffix:@".apple.com"] || [image.URL.host hasSuffix:@".cdn-apple.com"])) {
                fprintf(stderr,"No supported configuration or non-Apple HTTPS origin\n");
                exit(4);
            }
            NSOperatingSystemVersion s=image.operatingSystemVersion;
            printf("version=%ld.%ld.%ld build=%s min_vcpu=%lu min_bytes=%llu\n",
                (long)s.majorVersion,(long)s.minorVersion,(long)s.patchVersion,
                image.buildVersion.UTF8String,(unsigned long)limits.minimumSupportedCPUCount,
                (unsigned long long)limits.minimumSupportedMemorySize);
            if (image.URL.query || image.URL.user || image.URL.password) exit(5);
            puts(image.URL.absoluteString.UTF8String);
            exit(0);
        }];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW,30*NSEC_PER_SEC),dispatch_get_main_queue(),^{exit(6);});
        dispatch_main();
    }
}
